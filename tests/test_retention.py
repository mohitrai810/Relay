from sqlalchemy import func, select
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import get_session_factory, initialize_database
from relay.models import (
    AssertionSupersession,
    Conversation,
    ConversationMessage,
    ConversationSource,
    ExtractionBatch,
    ExtractionRun,
    Project,
    ProjectAssertion,
    RepositoryExcerpt,
    RepositoryFileEvidence,
    RepositorySnapshot,
    RepositoryTestResult,
    SourceSnapshot,
)


def _count(session, model):
    return session.scalar(select(func.count()).select_from(model))


def test_source_delete_removes_transcript_snapshot_and_derived_memory_only(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Retention"]).exit_code == 0
    url = "https://chatgpt.com/share/to-delete"
    assert runner.invoke(app, ["source", "add", url, "--project", "Retention"]).exit_code == 0
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        project = session.scalar(select(Project).where(Project.name == "Retention"))
        source = session.scalar(select(ConversationSource).where(ConversationSource.source_url == url))
        session.add(SourceSnapshot(source_id=source.id, content_type="text/html", content_hash="a" * 64, body=b"private"))
        conversation = Conversation(source_id=source.id, content_hash="b" * 64)
        session.add(conversation)
        session.flush()
        message = ConversationMessage(conversation_id=conversation.id, role="user", content="private transcript", sequence=0)
        session.add(message)
        session.flush()
        run = ExtractionRun(project_id=project.id, provider="openrouter", model="org/model:free", prompt_version="p1", schema_version="s1", role_policy="user_only", status="completed")
        session.add(run)
        session.flush()
        session.add(ExtractionBatch(run_id=run.id, batch_hash="b" * 64, status="completed", message_ids_json=[message.id], input_chars=10, input_tokens_estimate=3))
        derived = ProjectAssertion(project_id=project.id, kind="fact", content="derived", origin="conversation", evidence_message_id=message.id)
        unrelated = ProjectAssertion(project_id=project.id, kind="constraint", content="keep", origin="user", user_confirmed=True, status="accepted")
        other_source = ConversationSource(project_id=project.id, platform="chatgpt", source_url="https://chatgpt.com/share/keep")
        session.add_all([derived, unrelated, other_source])
        session.commit()
        source_id = source.id

    result = runner.invoke(app, ["source", "delete", source_id, "--project", "Retention", "--yes"])
    assert result.exit_code == 0, result.output
    with Session() as session:
        assert _count(session, ConversationSource) == 1
        assert _count(session, SourceSnapshot) == 0
        assert _count(session, Conversation) == 0
        assert _count(session, ConversationMessage) == 0
        assert _count(session, ExtractionRun) == 0
        assert _count(session, ExtractionBatch) == 0
        assertions = session.scalars(select(ProjectAssertion)).all()
        assert [item.content for item in assertions] == ["keep"]


def test_project_delete_removes_all_project_data_and_requires_confirmation(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Erase me"]).exit_code == 0
    assert runner.invoke(app, ["source", "add", "https://chatgpt.com/share/erase", "--project", "Erase me"]).exit_code == 0
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        project = session.scalar(select(Project).where(Project.name == "Erase me"))
        source = session.scalar(select(ConversationSource))
        session.add(SourceSnapshot(source_id=source.id, content_type="text/html", content_hash="c" * 64, body=b"private"))
        old = ProjectAssertion(project_id=project.id, kind="fact", content="old", origin="user", user_confirmed=True, status="accepted")
        new = ProjectAssertion(project_id=project.id, kind="fact", content="new", origin="user", user_confirmed=True, status="accepted")
        session.add_all([old, new])
        snapshot = RepositorySnapshot(project_id=project.id, repository_path="C:/repo", head_commit="d" * 40, changed_files=[], files=[])
        session.add(snapshot)
        session.flush()
        session.add(RepositoryFileEvidence(project_id=project.id, repository_snapshot_id=snapshot.id, file_path="README.md", content_hash="e" * 64, size_bytes=5, line_count=1))
        session.add(RepositoryExcerpt(project_id=project.id, repository_snapshot_id=snapshot.id, file_path="README.md", file_hash="f" * 64, excerpt_hash="a" * 64, start_line=1, end_line=1, content="private excerpt"))
        session.add(RepositoryTestResult(project_id=project.id, repository_snapshot_id=snapshot.id, command="pytest", exit_code=0, summary="passed", evidence_ref="test.log"))
        run = ExtractionRun(project_id=project.id, provider="openrouter", model="org/model:free", prompt_version="p1", schema_version="s1", role_policy="user_only", status="partial")
        session.add(run)
        session.flush()
        session.add(ExtractionBatch(run_id=run.id, batch_hash="a" * 64, status="retryable", message_ids_json=["message"], input_chars=12, input_tokens_estimate=3))
        session.add(AssertionSupersession(old_assertion_id=old.id, replacement_assertion_id=new.id))
        session.commit()

    declined = runner.invoke(app, ["project", "delete", "Erase me"], input="n\n")
    assert declined.exit_code != 0
    assert "Erase me" in runner.invoke(app, ["project", "list"]).output

    deleted = runner.invoke(app, ["project", "delete", "Erase me", "--yes"])
    assert deleted.exit_code == 0, deleted.output
    with Session() as session:
        assert _count(session, Project) == 0
        assert _count(session, ConversationSource) == 0
        assert _count(session, SourceSnapshot) == 0
        assert _count(session, ProjectAssertion) == 0
        assert _count(session, AssertionSupersession) == 0
        assert _count(session, RepositorySnapshot) == 0
        assert _count(session, RepositoryFileEvidence) == 0
        assert _count(session, RepositoryExcerpt) == 0
        assert _count(session, RepositoryTestResult) == 0
        assert _count(session, ExtractionRun) == 0
        assert _count(session, ExtractionBatch) == 0
