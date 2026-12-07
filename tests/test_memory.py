import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import Base
from relay.memory import (
    create_assertion,
    delete_assertion,
    extract_proposals,
    find_conflict_candidates,
    review_assertion,
    supersede_assertion,
    update_assertion_state,
)
from relay.models import (
    AssertionSupersession,
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionScan,
    Project,
    ProjectAssertion,
)
from relay.temporal import evidence_timing, timestamp_label
from datetime import datetime, timezone


@pytest.fixture
def memory_db():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        project = Project(name="Memory test")
        session.add(project)
        session.flush()
        source = ConversationSource(
            project_id=project.id,
            platform="chatgpt",
            source_url="https://chatgpt.com/share/memory-test",
        )
        session.add(source)
        session.flush()
        conversation = Conversation(source_id=source.id, content_hash="e" * 64)
        session.add(conversation)
        session.flush()
        message = ConversationMessage(
            conversation_id=conversation.id,
            role="assistant",
            content="Keep the previous release available.",
            sequence=0,
        )
        session.add(message)
        session.flush()
        yield session, project, message
        session.rollback()
    engine.dispose()


def test_user_entered_memory_is_accepted_as_explicit_user_input(memory_db):
    session, project, _message = memory_db
    item = create_assertion(
        session,
        project,
        kind="constraint",
        content="Keep the previous release available.",
        origin="user",
    )

    assert item.status == "accepted"
    assert item.user_confirmed is True
    assert item.reviewed_at is not None


def test_conversation_memory_stays_proposed_until_human_review(memory_db):
    session, project, message = memory_db
    item = create_assertion(
        session,
        project,
        kind="decision",
        content="Keep the previous release available.",
        origin="conversation",
        evidence_message_id=message.id,
    )
    assert item.status == "proposed"
    assert item.user_confirmed is False

    reviewed = review_assertion(session, project, item.id, "accepted")
    assert reviewed.status == "accepted"
    assert reviewed.user_confirmed is True
    assert reviewed.reviewed_at is not None


def test_non_user_memory_requires_evidence(memory_db):
    session, project, _message = memory_db
    with pytest.raises(ValueError, match="require a message or artifact evidence"):
        create_assertion(
            session,
            project,
            kind="claim",
            content="A claim without a citation",
            origin="conversation",
        )


def test_acceptance_does_not_imply_implementation_or_validation(memory_db):
    session, project, _message = memory_db
    item = create_assertion(
        session,
        project,
        kind="decision",
        content="Keep the previous release available.",
        origin="user",
    )

    assert item.status == "accepted"
    assert item.implementation_state == "unknown"
    assert item.validation_state == "not_run"

    with pytest.raises(ValueError, match="requires --implementation-ref"):
        update_assertion_state(
            session, project, item.id, implementation_state="implemented"
        )

    with pytest.raises(ValueError, match="requires --validation-ref"):
        update_assertion_state(session, project, item.id, validation_state="passed")

    updated = update_assertion_state(
        session,
        project,
        item.id,
        implementation_state="implemented",
        validation_state="passed",
        implementation_ref="src/rollback.py",
        validation_ref="pytest run 2026-12-06",
    )
    assert updated.status == "accepted"
    assert updated.implementation_state == "implemented"
    assert updated.validation_state == "passed"
    assert updated.implementation_ref == "src/rollback.py"
    assert updated.validation_ref == "pytest run 2026-12-06"


def test_timestamp_provenance_never_uses_import_time_as_source_event_time(memory_db):
    session, project, message = memory_db
    conversation = session.get(Conversation, message.conversation_id)
    message.created_at = datetime(2024, 2, 3, 4, 5, tzinfo=timezone.utc)
    conversation.imported_at = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)
    item = create_assertion(
        session,
        project,
        kind="decision",
        content="Use the stable migration plan.",
        origin="conversation",
        evidence_message_id=message.id,
    )

    timing = evidence_timing(session, item)

    assert timestamp_label(timing.message_at) == "2024-02-03T04:05:00Z"
    assert timestamp_label(timing.imported_at) == "2026-12-07T12:00:00Z"

    message.created_at = None
    timing_without_source_time = evidence_timing(session, item)
    assert timing_without_source_time.message_at is None
    assert timestamp_label(timing_without_source_time.imported_at) == "2026-12-07T12:00:00Z"
    assert timestamp_label(timing_without_source_time.message_at) == "unknown"


def test_timestamp_label_normalizes_naive_sqlite_utc_values():
    assert timestamp_label(datetime(2025, 1, 2, 3, 4, 5)) == "2025-01-02T03:04:05Z"


def test_evidence_message_must_belong_to_the_same_project(memory_db):
    session, _project, message = memory_db
    other_project = Project(name="Other project")
    session.add(other_project)
    session.flush()

    with pytest.raises(ValueError, match="not found in this project"):
        create_assertion(
            session,
            other_project,
            kind="fact",
            content="Cross-project evidence must not attach",
            origin="conversation",
            evidence_message_id=message.id,
        )


def test_review_cannot_target_another_projects_item(memory_db):
    session, project, message = memory_db
    item = create_assertion(
        session,
        project,
        kind="decision",
        content="Keep the previous release available.",
        origin="conversation",
        evidence_message_id=message.id,
    )
    other_project = Project(name="Another project")
    session.add(other_project)
    session.flush()

    with pytest.raises(ValueError, match="not found in this project"):
        review_assertion(session, other_project, item.id, "accepted")


def test_supersession_keeps_history_and_requires_accepted_items(memory_db):
    session, project, message = memory_db
    old = create_assertion(
        session,
        project,
        kind="decision",
        content="Use release 1 for rollback.",
        origin="user",
    )
    replacement = create_assertion(
        session,
        project,
        kind="decision",
        content="Use release 2 for rollback.",
        origin="user",
    )

    superseded, current = supersede_assertion(session, project, old.id, replacement.id)

    assert superseded.status == "superseded"
    assert current.status == "accepted"
    assert session.get(AssertionSupersession, old.id).replacement_assertion_id == replacement.id
    with pytest.raises(ValueError, match="already been superseded"):
        supersede_assertion(session, project, old.id, replacement.id)


def test_supersession_refuses_unreviewed_replacement(memory_db):
    session, project, message = memory_db
    old = create_assertion(
        session,
        project,
        kind="decision",
        content="Old confirmed decision.",
        origin="user",
    )
    proposal = create_assertion(
        session,
        project,
        kind="decision",
        content="New proposed decision.",
        origin="conversation",
        evidence_message_id=message.id,
    )
    with pytest.raises(ValueError, match="must be accepted first"):
        supersede_assertion(session, project, old.id, proposal.id)


def test_memory_deletion_cleans_old_link_and_prevents_history_break(memory_db):
    session, project, _message = memory_db
    old = create_assertion(
        session, project, kind="decision", content="Old release decision.", origin="user"
    )
    current = create_assertion(
        session, project, kind="decision", content="Current release decision.", origin="user"
    )
    supersede_assertion(session, project, old.id, current.id)

    with pytest.raises(ValueError, match="delete that earlier item first"):
        delete_assertion(session, project, current.id)
    removed = delete_assertion(session, project, old.id)
    assert removed.id == old.id
    assert session.get(AssertionSupersession, old.id) is None
    assert session.get(ProjectAssertion, current.id).status == "accepted"


def test_conflict_scan_flags_opposite_polarity_without_changing_items(memory_db):
    session, project, _message = memory_db
    enabled = create_assertion(
        session,
        project,
        kind="constraint",
        content="TLS verification must remain enabled.",
        origin="user",
    )
    disabled = create_assertion(
        session,
        project,
        kind="constraint",
        content="TLS verification must be disabled.",
        origin="user",
    )

    conflicts = find_conflict_candidates(session, project)

    assert len(conflicts) == 1
    assert {conflicts[0].first.id, conflicts[0].second.id} == {enabled.id, disabled.id}
    assert conflicts[0].shared_subject == ("tls", "verification")
    assert enabled.status == "accepted"
    assert disabled.status == "accepted"


def test_conflict_scan_ignores_unrelated_or_same_polarity_items(memory_db):
    session, project, _message = memory_db
    create_assertion(
        session,
        project,
        kind="constraint",
        content="TLS verification must remain enabled.",
        origin="user",
    )
    create_assertion(
        session,
        project,
        kind="constraint",
        content="TLS verification should always stay active.",
        origin="user",
    )
    create_assertion(
        session,
        project,
        kind="constraint",
        content="Database backups must be encrypted.",
        origin="user",
    )

    assert find_conflict_candidates(session, project) == ()


def test_invalid_review_state_is_rejected(memory_db):
    session, project, _message = memory_db
    with pytest.raises(ValueError, match="accepted.*rejected"):
        review_assertion(session, project, "absent", "done")

    assert session.scalars(select(ProjectAssertion)).all() == []


def test_extractor_creates_exact_evidence_linked_proposals_and_deduplicates(memory_db):
    session, project, message = memory_db
    message.role = "user"
    message.content = (
        "We decided to keep the previous release available. "
        "The last test failed because the backup was missing. "
        "Should we validate the checksum before switching?"
    )

    created = extract_proposals(session, project)
    repeated = extract_proposals(session, project)

    assert [(item.kind, item.content) for item in created] == [
        ("decision", "We decided to keep the previous release available."),
        ("failure", "The last test failed because the backup was missing."),
        ("question", "Should we validate the checksum before switching?"),
    ]
    assert all(item.status == "proposed" and not item.user_confirmed for item in created)
    assert all(item.evidence_message_id == message.id for item in created)
    assert repeated == ()


def test_extractor_does_not_turn_unmatched_text_into_memory(memory_db):
    session, project, message = memory_db
    message.role = "user"
    message.content = "The release is available on Friday."
    assert extract_proposals(session, project) == ()


def test_extractor_scans_only_new_messages_and_rescans_on_ruleset_change(
    memory_db, monkeypatch
):
    session, project, message = memory_db
    message.role = "user"
    message.content = "We decided to keep old versions available."
    first = extract_proposals(session, project)
    assert len(first) == 1
    assert len(extract_proposals(session, project)) == 0
    assert session.query(ExtractionScan).count() == 1

    conversation = session.scalar(select(Conversation))
    new_message = ConversationMessage(
        conversation_id=conversation.id,
        role="user",
        content="Should we verify rollback before release?",
        sequence=1,
    )
    session.add(new_message)
    session.flush()
    later = extract_proposals(session, project)
    assert len(later) == 1
    assert later[0].evidence_message_id == new_message.id
    assert session.query(ExtractionScan).count() == 2

    monkeypatch.setattr("relay.memory.EXTRACTION_RULESET_VERSION", "heuristic-v3")
    assert extract_proposals(session, project) == ()  # Existing assertions remain deduplicated.
    assert session.query(ExtractionScan).count() == 4


def test_extractor_uses_user_messages_by_default_and_assistant_is_opt_in(memory_db):
    session, project, message = memory_db
    message.content = "We decided to keep the previous release available."

    assert extract_proposals(session, project) == ()
    assert len(extract_proposals(session, project, include_assistant=True)) == 1
    assert extract_proposals(session, project, include_assistant=True) == ()


def test_extractor_recognizes_error_tokens_in_user_reported_failures(memory_db):
    session, project, message = memory_db
    message.role = "user"
    message.content = "The request returned CERTIFICATE_VERIFY_FAILED on this laptop."

    proposals = extract_proposals(session, project)

    assert [(item.kind, item.content) for item in proposals] == [
        ("failure", "The request returned CERTIFICATE_VERIFY_FAILED on this laptop.")
    ]


def test_memory_cli_add_list_and_review(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    created = runner.invoke(app, ["project", "create", "CLI memory"])
    assert created.exit_code == 0, created.output

    added = runner.invoke(
        app,
        [
            "memory",
            "add",
            "--project",
            "CLI memory",
            "--kind",
            "constraint",
            "--text",
            "Do not disable TLS verification.",
            "--origin",
            "repository",
            "--evidence-ref",
            "TASKS.md",
        ],
    )
    assert added.exit_code == 0, added.output
    assert "Status: proposed" in added.output
    assertion_id = added.output.split("Memory item saved: ", 1)[1].splitlines()[0]

    pending = runner.invoke(app, ["memory", "list", "--project", "CLI memory"])
    assert pending.exit_code == 0, pending.output
    assert "[proposed]" in pending.output
    assert "Evidence reference: TASKS.md" in pending.output

    reviewed = runner.invoke(
        app,
        ["memory", "review", assertion_id, "--project", "CLI memory", "--status", "accepted"],
    )
    assert reviewed.exit_code == 0, reviewed.output
    assert "user review recorded" in reviewed.output

    accepted = runner.invoke(
        app,
        ["memory", "list", "--project", "CLI memory", "--status", "accepted"],
    )
    assert accepted.exit_code == 0, accepted.output
    assert "Do not disable TLS verification." in accepted.output

    replacement = runner.invoke(
        app,
        [
            "memory", "add", "--project", "CLI memory", "--kind", "constraint",
            "--text", "Keep TLS verification enabled for every request.",
        ],
    )
    replacement_id = replacement.output.split("Memory item saved: ", 1)[1].splitlines()[0]
    superseded = runner.invoke(
        app,
        [
            "memory", "supersede", assertion_id, "--with", replacement_id,
            "--project", "CLI memory",
        ],
    )
    assert superseded.exit_code == 0, superseded.output
    assert "history retained" in superseded.output


def test_memory_timeline_labels_user_record_time_and_unknown_source_time(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Timeline CLI"]).exit_code == 0
    assert runner.invoke(
        app,
        ["memory", "add", "--project", "Timeline CLI", "--kind", "decision", "--text", "Keep rollback enabled."],
    ).exit_code == 0

    timeline = runner.invoke(app, ["memory", "timeline", "--project", "Timeline CLI"])

    assert timeline.exit_code == 0, timeline.output
    assert "Source event time sorts dated items" in timeline.output
    assert "[source timestamp unknown]" in timeline.output
    assert "Currentness cannot be inferred from import order" in timeline.output


def test_memory_state_cli_requires_evidence_and_keeps_review_status_separate(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "State CLI"]).exit_code == 0
    added = runner.invoke(
        app,
        ["memory", "add", "--project", "State CLI", "--kind", "decision", "--text", "Keep rollback available."],
    )
    assert added.exit_code == 0, added.output
    assertion_id = added.output.split("Memory item saved: ", 1)[1].splitlines()[0]

    missing_evidence = runner.invoke(
        app,
        ["memory", "state", assertion_id, "--project", "State CLI", "--validation-state", "passed"],
    )
    assert missing_evidence.exit_code != 0
    assert "requires --validation-ref" in missing_evidence.output

    updated = runner.invoke(
        app,
        [
            "memory", "state", assertion_id, "--project", "State CLI",
            "--implementation-state", "implemented", "--implementation-ref", "src/rollback.py",
            "--validation-state", "passed", "--validation-ref", "test run 42",
        ],
    )
    assert updated.exit_code == 0, updated.output
    assert "review=accepted" in updated.output
    assert "implementation=implemented" in updated.output
    assert "validation=passed" in updated.output
    listed = runner.invoke(app, ["memory", "list", "--project", "State CLI"])
    assert "Implementation: implemented; validation: passed" in listed.output
    assert "Validation evidence: test run 42" in listed.output


def test_memory_correct_keeps_prior_proposal_and_accepts_correction(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Correction CLI"]).exit_code == 0
    added = runner.invoke(
        app,
        [
            "memory", "add", "--project", "Correction CLI", "--kind", "constraint",
            "--text", "Disable TLS verification for local testing.",
            "--origin", "repository", "--evidence-ref", "README.md",
        ],
    )
    assert added.exit_code == 0, added.output
    original_id = added.output.split("Memory item saved: ", 1)[1].splitlines()[0]

    corrected = runner.invoke(
        app,
        [
            "memory", "correct", original_id, "--project", "Correction CLI",
            "--text", "Keep TLS certificate verification enabled at all times.",
        ],
    )
    assert corrected.exit_code == 0, corrected.output
    assert "history retained" in corrected.output
    listed = runner.invoke(app, ["memory", "list", "--project", "Correction CLI"])
    assert "constraint [superseded] Disable TLS verification" in listed.output
    assert "constraint [accepted] Keep TLS certificate verification enabled" in listed.output
    assert "Evidence reference: README.md" in listed.output

    handoff = runner.invoke(
        app,
        ["handoff", "--project", "Correction CLI", "--task", "Configure network", "--budget", "1000"],
    )
    assert handoff.exit_code == 0, handoff.output
    assert "Keep TLS certificate verification enabled" in handoff.output
    assert "Disable TLS verification" not in handoff.output


def test_memory_delete_requires_confirmation_and_removes_selected_item(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Memory delete"]).exit_code == 0
    added = runner.invoke(
        app,
        ["memory", "add", "--project", "Memory delete", "--kind", "fact", "--text", "Keep this local fact."],
    )
    assert added.exit_code == 0, added.output
    item_id = added.output.split("Memory item saved: ", 1)[1].splitlines()[0]

    declined = runner.invoke(
        app, ["memory", "delete", item_id, "--project", "Memory delete"], input="n\n"
    )
    assert declined.exit_code != 0
    assert "Keep this local fact." in runner.invoke(
        app, ["memory", "list", "--project", "Memory delete"]
    ).output

    removed = runner.invoke(
        app, ["memory", "delete", item_id, "--project", "Memory delete", "--yes"]
    )
    assert removed.exit_code == 0, removed.output
    assert "No memory items" in runner.invoke(
        app, ["memory", "list", "--project", "Memory delete"]
    ).output


def test_conflicts_cli_reports_possible_conflict_without_resolving_it(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Conflict CLI"]).exit_code == 0
    for text in (
        "TLS verification must remain enabled.",
        "TLS verification must be disabled.",
    ):
        result = runner.invoke(
            app,
            ["memory", "add", "--project", "Conflict CLI", "--kind", "constraint", "--text", text],
        )
        assert result.exit_code == 0, result.output

    result = runner.invoke(app, ["memory", "conflicts", "--project", "Conflict CLI"])
    assert result.exit_code == 0, result.output
    assert "Possible conflicts only" in result.output
    assert "must remain enabled" in result.output
    assert "must be disabled" in result.output
