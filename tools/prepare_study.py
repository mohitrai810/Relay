"""Create safe labeled-comparison templates and blinded review packets."""

import argparse
import json
from pathlib import Path
import random

from tools.evaluate_comparison import evaluate_comparison


REVIEW_NOTE_FIELDS = (
    "missing_critical_state",
    "misleading_completion_claims",
    "unclear_evidence",
    "redundant_clarification_questions",
)


def create_template(path: Path, *, task: str, budget_tokens: int) -> None:
    if not task.strip() or isinstance(budget_tokens, bool) or budget_tokens <= 0:
        raise ValueError("A non-empty task and positive token budget are required.")
    payload = {
        "description": "Fill with a manually labeled project/task comparison; keep private history outside Git.",
        "case_id": path.stem,
        "task": task.strip(),
        "budget_tokens": budget_tokens,
        "required_items": [],
        "unsupported_claims": [],
        "evidence_references": {},
        "outputs": {
            "baseline": {
                "text": "",
                "continuation_rating": None,
                "task_outcome": None,
                "task_outcome_notes": "",
            },
            "relay": {
                "text": "",
                "continuation_rating": None,
                "task_outcome": None,
                "task_outcome_notes": "",
            },
        },
    }
    _write_new_json(path, payload)


def prepare_blind_packet(fixture: Path, output_dir: Path, *, seed: int | None = None) -> tuple[Path, Path]:
    evaluate_comparison(fixture)
    payload = json.loads(fixture.read_text(encoding="utf-8"))
    output_dir.mkdir(parents=True, exist_ok=True)
    packet_path = output_dir / f"{fixture.stem}_blind.json"
    key_path = output_dir / f"{fixture.stem}_answer_key.json"
    if packet_path.exists() or key_path.exists():
        raise FileExistsError("Study packet or answer key already exists; choose a new output directory.")

    rng = random.Random(seed)
    baseline_first = bool(rng.getrandbits(1))
    labels = {"baseline": "A" if baseline_first else "B", "relay": "B" if baseline_first else "A"}
    blind_outputs = {}
    key_outputs = {}
    for system, label in labels.items():
        source = payload["outputs"][system]
        blind_outputs[label] = {
            "text": source["text"],
            "continuation_rating": None,
            "task_outcome": None,
            "task_outcome_notes": "",
            "review_notes": {field: "" for field in REVIEW_NOTE_FIELDS},
        }
        key_outputs[label] = system
    packet = {
        "case_id": payload.get("case_id", fixture.stem),
        "task": payload.get("task", ""),
        "budget_tokens": payload["budget_tokens"],
        "review_instructions": (
            "Keep the A/B mapping hidden. For a task run, give each output to a fresh session "
            "with the same task, model, tools, and budget; record its outcome as completed, "
            "partial, blocked, or failed and briefly note evidence or failure. Then rate each "
            "handoff's usefulness from 1 (poor) to 5 (excellent) and note missing critical state, "
            "misleading completion claims, unclear evidence, or redundant clarification questions."
        ),
        "outputs": blind_outputs,
    }
    key = {
        "case_id": payload.get("case_id", fixture.stem),
        "mapping": key_outputs,
    }
    _write_new_json(packet_path, packet)
    try:
        _write_new_json(key_path, key)
    except Exception:
        packet_path.unlink(missing_ok=True)
        raise
    return packet_path, key_path


def merge_blind_ratings(
    packet_path: Path, key_path: Path, fixture_path: Path, output_path: Path
) -> None:
    packet = json.loads(packet_path.read_text(encoding="utf-8"))
    key = json.loads(key_path.read_text(encoding="utf-8"))
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    if not (packet.get("case_id") == key.get("case_id") == fixture.get("case_id", fixture_path.stem)):
        raise ValueError("Blind packet, key, and labeled fixture case IDs do not match.")
    mapping = key.get("mapping")
    ratings = {
        label: packet.get("outputs", {}).get(label, {}).get("continuation_rating")
        for label in ("A", "B")
    }
    review_notes = {
        label: packet.get("outputs", {}).get(label, {}).get("review_notes", {})
        for label in ("A", "B")
    }
    task_outcomes = {
        label: packet.get("outputs", {}).get(label, {}).get("task_outcome")
        for label in ("A", "B")
    }
    outcome_notes = {
        label: packet.get("outputs", {}).get(label, {}).get("task_outcome_notes", "")
        for label in ("A", "B")
    }
    if not isinstance(mapping, dict) or set(mapping) != {"A", "B"}:
        raise ValueError("Answer key must map labels A and B to the two systems.")
    if any(
        not isinstance(score, int) or isinstance(score, bool) or score < 1 or score > 5
        for score in ratings.values()
    ):
        raise ValueError("Both blind outputs need a continuation rating from 1 to 5.")
    if set(mapping.values()) != {"baseline", "relay"}:
        raise ValueError("Answer key has an invalid system mapping.")
    for label, notes in review_notes.items():
        if not isinstance(notes, dict) or any(
            not isinstance(notes.get(field, ""), str) for field in REVIEW_NOTE_FIELDS
        ):
            raise ValueError(f"Output {label} review_notes fields must be text.")
    if any(
        outcome is not None
        and (not isinstance(outcome, str) or outcome not in {"completed", "partial", "blocked", "failed"})
        for outcome in task_outcomes.values()
    ):
        raise ValueError("Task outcomes must be completed, partial, blocked, failed, or blank.")
    if any(not isinstance(notes, str) for notes in outcome_notes.values()):
        raise ValueError("Task outcome notes must be text.")
    result = json.loads(json.dumps(fixture))
    for label, system in mapping.items():
        result["outputs"][system]["continuation_rating"] = ratings[label]
        result["outputs"][system]["task_outcome"] = task_outcomes[label]
        result["outputs"][system]["task_outcome_notes"] = outcome_notes[label]
        result["outputs"][system]["review_notes"] = {
            field: review_notes[label].get(field, "") for field in REVIEW_NOTE_FIELDS
        }
    _write_new_json(output_path, result)


def _write_new_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(payload, handle, indent=2, ensure_ascii=False)
        handle.write("\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--template", type=Path, help="Create a blank labeled comparison JSON.")
    mode.add_argument("--fixture", type=Path, help="Prepare a blinded packet from a completed fixture.")
    mode.add_argument("--merge-ratings", action="store_true", help="Merge completed blind ratings into a labeled fixture.")
    parser.add_argument("--task", help="Task text, required with --template.")
    parser.add_argument("--budget", type=int, default=4000, help="Budget, used with --template.")
    parser.add_argument("--output-dir", type=Path, help="Destination directory, required with --fixture.")
    parser.add_argument("--seed", type=int, help="Optional seed for reproducible A/B order.")
    parser.add_argument("--packet", type=Path, help="Completed blind packet, used with --merge-ratings.")
    parser.add_argument("--key", type=Path, help="Private answer key, used with --merge-ratings.")
    parser.add_argument("--source-fixture", type=Path, help="Original labeled fixture, used with --merge-ratings.")
    parser.add_argument("--output", type=Path, help="New rated fixture path, used with --merge-ratings.")
    args = parser.parse_args()
    try:
        if args.template:
            if not args.task:
                parser.error("--task is required with --template")
            create_template(args.template, task=args.task, budget_tokens=args.budget)
            print(f"Comparison template created: {args.template}")
        elif args.fixture:
            if args.output_dir is None:
                parser.error("--output-dir is required with --fixture")
            packet, key = prepare_blind_packet(args.fixture, args.output_dir, seed=args.seed)
            print(f"Blind review packet: {packet}")
            print(f"Keep this mapping private until ratings are complete: {key}")
        else:
            if not all((args.packet, args.key, args.source_fixture, args.output)):
                parser.error("--packet, --key, --source-fixture, and --output are required with --merge-ratings")
            merge_blind_ratings(args.packet, args.key, args.source_fixture, args.output)
            print(f"Rated labeled fixture created: {args.output}")
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from exc


if __name__ == "__main__":
    main()
