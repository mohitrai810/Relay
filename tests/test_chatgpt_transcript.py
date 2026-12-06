from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.chatgpt_transcript import ChatGPTTranscriptError, parse_chatgpt_transcript
from relay.cli.main import app
from relay.database import Base
from relay.models import Project


SAMPLE = b"""You said:
Please keep the rollback artifact.

ChatGPT said:
Use this command:
```powershell
relay verify --strict
```

You said:
Keep TLS checks enabled.
"""


def test_parser_preserves_order_roles_and_multiline_code():
    conversation = parse_chatgpt_transcript(SAMPLE)

    assert [item.role for item in conversation.messages] == ["user", "assistant", "user"]
    assert [item.sequence for item in conversation.messages] == [0, 1, 2]
    assert conversation.messages[1].content == (
        "Use this command:\n```powershell\nrelay verify --strict\n```"
    )
    assert conversation.messages[0].metadata["source_format"] == "chatgpt_copied_transcript"
    assert conversation.messages[0].provider_message_id is None


@pytest.mark.parametrize(
    "data",
    [b"", b"stray text", b"You said:\n\nChatGPT said:\n"],
)
def test_parser_rejects_empty_or_unlabeled_transcripts(data):
    with pytest.raises(ChatGPTTranscriptError):
        parse_chatgpt_transcript(data)


def test_parser_enforces_size_and_utf8_limits():
    with pytest.raises(ChatGPTTranscriptError, match="UTF-8"):
        parse_chatgpt_transcript(b"You said:\n\xff")
    with pytest.raises(ChatGPTTranscriptError, match="10 MiB"):
        parse_chatgpt_transcript(b" " * (10 * 1024 * 1024 + 1))


def test_cli_import_is_idempotent_and_reuses_saved_share_source(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    transcript = tmp_path / "rendered.txt"
    transcript.write_bytes(SAMPLE)
    url = "https://chatgpt.com/share/example123"
    runner = CliRunner()

    assert runner.invoke(app, ["project", "create", "Transcript import"]).exit_code == 0
    assert runner.invoke(app, ["source", "add", url, "--project", "Transcript import"]).exit_code == 0
    args = [
        "conversation", "import-chatgpt-transcript", str(transcript),
        "--source-url", url, "--project", "Transcript import",
    ]
    first = runner.invoke(app, args)
    assert first.exit_code == 0, first.output
    assert "1 new, 0 updated, 0 unchanged" in first.output
    again = runner.invoke(app, args)
    assert again.exit_code == 0, again.output
    assert "0 new, 0 updated, 1 unchanged" in again.output

    shown = runner.invoke(app, ["conversation", "list", "--project", "Transcript import"])
    assert shown.exit_code == 0, shown.output
    assert "3 messages" in shown.output
    conversation_id = shown.output.split("[")[1].split("]", 1)[0]
    details = runner.invoke(
        app, ["conversation", "show", conversation_id, "--project", "Transcript import"]
    )
    assert details.exit_code == 0, details.output
    assert "Parser version: chatgpt-copied-transcript-v1" in details.output


def test_cli_import_reads_transcript_from_stdin_without_temp_file(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    url = "https://chatgpt.com/share/clipboard-example"
    runner = CliRunner()

    assert runner.invoke(app, ["project", "create", "Clipboard import"]).exit_code == 0
    result = runner.invoke(
        app,
        [
            "conversation", "import-chatgpt-transcript", "-",
            "--source-url", url,
            "--project", "Clipboard import",
        ],
        input=SAMPLE.decode("utf-8"),
    )

    assert result.exit_code == 0, result.output
    assert "1 new, 0 updated, 0 unchanged conversations; 3 messages written" in result.output
    shown = runner.invoke(app, ["conversation", "list", "--project", "Clipboard import"])
    assert shown.exit_code == 0, shown.output
    assert "3 messages" in shown.output


def test_import_rejects_non_chatgpt_source_url(tmp_path):
    from relay.chatgpt_transcript import import_chatgpt_transcript

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        project = Project(name="Bad URL")
        session.add(project)
        session.flush()
        with pytest.raises(ChatGPTTranscriptError, match="ChatGPT share link"):
            import_chatgpt_transcript(
                Path("missing.txt"), "https://claude.ai/share/example", session, project
            )
    engine.dispose()
