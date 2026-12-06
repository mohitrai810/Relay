import json
from pathlib import Path

import pytest

from tools.evaluate_comparison import evaluate_batch
from tools.prepare_study import create_template, merge_blind_ratings, prepare_blind_packet


FIXTURE = Path(__file__).parent / "fixtures" / "comparison_eval_synthetic.json"


def test_batch_evaluator_aggregates_multiple_labeled_cases(tmp_path):
    import_dir = tmp_path / "cases"
    import_dir.mkdir()
    for name in ("case-1", "case-2"):
        (import_dir / f"{name}.json").write_bytes(FIXTURE.read_bytes())

    results = evaluate_batch(import_dir)

    assert results["baseline"].cases == 2
    assert results["baseline"].mean_decision_recall == 0.5
    assert results["relay"].mean_decision_recall == 1.0
    assert results["relay"].within_budget_cases == 2


def test_batch_evaluator_reports_paired_recall_and_rating_outcomes(tmp_path):
    import_dir = tmp_path / "cases"
    import_dir.mkdir()
    for index, (baseline_rating, relay_rating) in enumerate(((2, 4), (4, 4))):
        payload = json.loads(FIXTURE.read_text(encoding="utf-8"))
        payload["outputs"]["baseline"]["continuation_rating"] = baseline_rating
        payload["outputs"]["relay"]["continuation_rating"] = relay_rating
        payload["outputs"]["baseline"]["task_outcome"] = "partial"
        payload["outputs"]["relay"]["task_outcome"] = "completed" if index == 0 else "partial"
        (import_dir / f"case-{index}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )

    results = evaluate_batch(import_dir)
    paired = results["paired"]

    assert paired.cases == 2
    assert paired.mean_decision_recall_delta == 0.5
    assert paired.rated_pairs == 2
    assert paired.mean_rating_delta == 1.0
    assert paired.relay_rating_wins == 1
    assert paired.rating_ties == 1
    assert paired.relay_rating_losses == 0
    assert paired.outcome_pairs == 2
    assert paired.relay_completed_advantages == 1
    assert paired.baseline_completed_advantages == 0
    assert paired.both_completed == 0
    assert paired.neither_completed == 1
    assert results["baseline"].task_outcomes["partial"] == 2
    assert results["relay"].task_outcomes["completed"] == 1


def test_template_creation_is_explicit_and_avoids_overwrite(tmp_path):
    path = tmp_path / "case.json"
    create_template(path, task="Add rollback checks", budget_tokens=4000)
    template = json.loads(path.read_text(encoding="utf-8"))
    assert template["task"] == "Add rollback checks"
    assert template["budget_tokens"] == 4000
    assert template["outputs"]["baseline"]["text"] == ""
    with pytest.raises(FileExistsError):
        create_template(path, task="Overwrite attempt", budget_tokens=4000)


def test_blind_packet_keeps_mapping_in_a_separate_file(tmp_path):
    packet_path, key_path = prepare_blind_packet(FIXTURE, tmp_path / "blind", seed=12)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    key = json.loads(key_path.read_text(encoding="utf-8"))

    assert set(packet["outputs"]) == {"A", "B"}
    assert set(key["mapping"]) == {"A", "B"}
    assert set(key["mapping"].values()) == {"baseline", "relay"}
    assert "baseline" not in packet["outputs"]
    assert "relay" not in packet["outputs"]
    assert all(output["continuation_rating"] is None for output in packet["outputs"].values())
    assert all(
        set(output["review_notes"]) == {
            "missing_critical_state",
            "misleading_completion_claims",
            "unclear_evidence",
            "redundant_clarification_questions",
        }
        for output in packet["outputs"].values()
    )
    with pytest.raises(FileExistsError):
        prepare_blind_packet(FIXTURE, tmp_path / "blind", seed=12)


def test_blind_ratings_merge_back_by_private_answer_key(tmp_path):
    packet_path, key_path = prepare_blind_packet(FIXTURE, tmp_path / "blind", seed=12)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    packet["outputs"]["A"]["continuation_rating"] = 4
    packet["outputs"]["B"]["continuation_rating"] = 2
    packet["outputs"]["A"]["task_outcome"] = "completed"
    packet["outputs"]["B"]["task_outcome"] = "blocked"
    packet["outputs"]["A"]["task_outcome_notes"] = "Finished with required tests."
    packet["outputs"]["A"]["review_notes"]["missing_critical_state"] = "Missed the TLS condition."
    packet_path.write_text(json.dumps(packet), encoding="utf-8")
    key = json.loads(key_path.read_text(encoding="utf-8"))
    output_path = tmp_path / "rated.json"

    merge_blind_ratings(packet_path, key_path, FIXTURE, output_path)

    rated = json.loads(output_path.read_text(encoding="utf-8"))
    for label, system in key["mapping"].items():
        assert rated["outputs"][system]["continuation_rating"] == packet["outputs"][label]["continuation_rating"]
        assert rated["outputs"][system]["review_notes"] == packet["outputs"][label]["review_notes"]
        assert rated["outputs"][system]["task_outcome"] == packet["outputs"][label]["task_outcome"]
        assert rated["outputs"][system]["task_outcome_notes"] == packet["outputs"][label]["task_outcome_notes"]
    with pytest.raises(FileExistsError):
        merge_blind_ratings(packet_path, key_path, FIXTURE, output_path)


def test_blind_rating_merge_rejects_non_text_review_notes(tmp_path):
    packet_path, key_path = prepare_blind_packet(FIXTURE, tmp_path / "blind", seed=12)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    for output in packet["outputs"].values():
        output["continuation_rating"] = 3
    packet["outputs"]["A"]["review_notes"]["unclear_evidence"] = ["not text"]
    packet_path.write_text(json.dumps(packet), encoding="utf-8")
    with pytest.raises(ValueError, match="review_notes fields must be text"):
        merge_blind_ratings(packet_path, key_path, FIXTURE, tmp_path / "rated.json")


def test_blind_rating_merge_rejects_invalid_task_outcome(tmp_path):
    packet_path, key_path = prepare_blind_packet(FIXTURE, tmp_path / "blind", seed=12)
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    for output in packet["outputs"].values():
        output["continuation_rating"] = 3
    packet["outputs"]["A"]["task_outcome"] = "probably"
    packet_path.write_text(json.dumps(packet), encoding="utf-8")

    with pytest.raises(ValueError, match="Task outcomes"):
        merge_blind_ratings(packet_path, key_path, FIXTURE, tmp_path / "rated.json")
