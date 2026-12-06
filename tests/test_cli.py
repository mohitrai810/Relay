from typer.testing import CliRunner
from sqlalchemy import select

from relay.cli.main import app
from relay.database import get_session_factory, initialize_database
from relay.models import (
    Conversation,
    ConversationMessage,
    ConversationSource,
    Project,
    ProjectAssertion,
    RepositorySnapshot,
)


runner = CliRunner()


def test_hello_command():
    result = runner.invoke(app, ["hello"])

    assert result.exit_code == 0
    assert "Relay is alive." in result.stdout


def test_version_command():
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert "Relay v0.1.0" in result.stdout


def test_source_detect_distinguishes_recognition_from_parser_support():
    supported = runner.invoke(app, [
        "source", "detect", "https://chatgpt.com/share/example"
    ])
    unsupported = runner.invoke(app, [
        "source", "detect", "https://claude.ai/share/example"
    ])

    assert supported.exit_code == 0, supported.output
    assert "Parser: chatgpt-share-html-v1" in supported.output
    assert unsupported.exit_code == 0, unsupported.output
    assert "Parser: unavailable" in unsupported.output
    assert "does not mean transcript import is supported" in unsupported.output


def test_project_status_summarizes_ingestion_memory_and_repository(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    result = runner.invoke(app, ["project", "create", "Status view"])
    assert result.exit_code == 0, result.output
    assert runner.invoke(
        app, ["source", "add", "https://chatgpt.com/share/status", "--project", "Status view"]
    ).exit_code == 0
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        project = session.scalar(select(Project).where(Project.name == "Status view"))
        source = session.scalar(select(ConversationSource))
        conversation = Conversation(source_id=source.id, content_hash="a" * 64)
        session.add(conversation)
        session.flush()
        session.add(ConversationMessage(
            conversation_id=conversation.id, role="assistant", content="A status message.", sequence=0
        ))
        session.add(ProjectAssertion(
            project_id=project.id, kind="task", content="Proposed work item", origin="repository",
            evidence_ref="TASKS.md", status="proposed",
        ))
        session.add(RepositorySnapshot(
            project_id=project.id, repository_path="C:/relay", head_commit="b" * 40,
            branch="main", changed_files=["src/relay/cli/main.py"], files=["README.md"],
        ))
        session.commit()

    status = runner.invoke(app, ["project", "status", "Status view"])
    assert status.exit_code == 0, status.output
    assert "Sources: 1 (pending=1)" in status.output
    assert "Conversations: 1; messages: 1" in status.output
    assert "Memory: 1 (proposed=1)" in status.output
    assert "branch=main" in status.output
    assert "working_tree=dirty" in status.output
