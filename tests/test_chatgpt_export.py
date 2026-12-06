from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.chatgpt_export import (
    ChatGPTExportError,
    import_chatgpt_export,
    parse_chatgpt_export,
)
from relay.cli.main import app
from relay.database import Base
from relay.models import Conversation, ConversationMessage, ConversationSource, Project


FIXTURE = Path(__file__).parent / "fixtures" / "chatgpt_export_synthetic.json"


def test_export_parser_selects_current_branch_and_preserves_provenance():
    (conversation,) = parse_chatgpt_export(FIXTURE.read_bytes())

    assert conversation.provider_id == "conv-123"
    assert conversation.title == "Rollback plan"
    assert [message.provider_message_id for message in conversation.normalized.messages] == [
        "provider-user-1",
        "provider-assistant-1",
        "provider-assistant-final",
    ]
    assert conversation.normalized.messages[2].parent_provider_message_id == "provider-assistant-1"
    assert conversation.normalized.messages[2].content == (
        "Switch only after verification.\n[1 non-text attachment(s) omitted]"
    )
    assert "Alternative branch" not in " ".join(
        message.content for message in conversation.normalized.messages
    )


def test_export_parser_rejects_ambiguous_branch_without_current_node():
    data = FIXTURE.read_text(encoding="utf-8").replace('"current_node": "assistant-final",', '"current_node": null,')
    with pytest.raises(ChatGPTExportError, match="multiple or missing branch tips"):
        parse_chatgpt_export(data.encode("utf-8"))


def test_export_import_is_idempotent_and_updates_changed_conversations(tmp_path):
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    export_path = tmp_path / "conversations.json"
    export_path.write_bytes(FIXTURE.read_bytes())
    with Session(engine) as session:
        project = Project(name="Export test")
        session.add(project)
        session.flush()

        first = import_chatgpt_export(export_path, session, project)
        session.commit()
        assert (first.created, first.updated, first.unchanged, first.messages) == (1, 0, 0, 3)
        imported_conversation = session.scalar(select(Conversation))
        assert imported_conversation.parser_version == "chatgpt-export-json-v1"

        repeated = import_chatgpt_export(export_path, session, project)
        session.commit()
        assert (repeated.created, repeated.updated, repeated.unchanged) == (0, 0, 1)

        changed_data = FIXTURE.read_text(encoding="utf-8").replace(
            "Switch only after verification.", "Switch only after two checks."
        )
        export_path.write_text(changed_data, encoding="utf-8")
        updated = import_chatgpt_export(export_path, session, project)
        session.commit()
        assert (updated.created, updated.updated, updated.unchanged) == (0, 1, 0)
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
        assert session.scalar(select(func.count()).select_from(ConversationMessage)) == 3
        assert session.scalar(select(func.count()).select_from(ConversationSource)) == 1
        final_message = session.scalar(
            select(ConversationMessage).where(ConversationMessage.sequence == 2)
        )
        assert "two checks" in final_message.content
    engine.dispose()


def test_export_import_cli_runs_offline_and_is_repeatable(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    runner = CliRunner()
    export_path = tmp_path / "conversations.json"
    export_path.write_bytes(FIXTURE.read_bytes())

    assert runner.invoke(app, ["project", "create", "Export CLI"]).exit_code == 0
    args = [
        "conversation", "import-chatgpt-json", str(export_path), "--project", "Export CLI"
    ]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "1 new, 0 updated, 0 unchanged" in first.output
    repeated = runner.invoke(app, args)
    assert repeated.exit_code == 0, repeated.output
    assert "0 new, 0 updated, 1 unchanged" in repeated.output
