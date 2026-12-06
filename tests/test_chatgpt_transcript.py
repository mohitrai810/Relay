from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from relay.chatgpt_transcript import (
    ChatGPTTranscriptError,
    parse_chatgpt_transcript,
    parse_labeled_transcript,
    render_copied_page_transcript,
    write_prepared_transcript,
)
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


def test_provider_neutral_parser_preserves_multiline_role_labeled_messages():
    result = parse_labeled_transcript(
        b"User:\nKeep the build reproducible.\n\nAssistant:\nUse this command:\npython -m pytest\n"
    )
    assert [message.role for message in result.messages] == ["user", "assistant"]
    assert result.messages[1].content == "Use this command:\npython -m pytest"
    assert result.messages[0].metadata["source_format"] == "provider_labeled_copied_transcript"


def test_provider_neutral_parser_accepts_claude_visible_labels_and_inline_text():
    result = parse_labeled_transcript(
        b"You said: Can you summarize this?\nMore user context.\n\n"
        b"Claude responded: Here is a summary.\nSecond line.\n"
    )
    assert [message.role for message in result.messages] == ["user", "assistant"]
    assert result.messages[0].content == "Can you summarize this?\nMore user context."
    assert result.messages[1].content == "Here is a summary.\nSecond line."


def test_page_copy_preparation_skips_chrome_and_removes_duplicate_inline_text():
    copied_page = (
        b"Claude\nChats and tasks\nOld conversation\n"
        b"You said: What should we do?\nWhat should we do?\nMar 14\nCopy\n"
        b"Claude responded: Make a checklist.\nMake a checklist.\nCopy\nRead aloud\n"
    )
    rendered, count = render_copied_page_transcript(
        copied_page, "https://claude.ai/share/example"
    )
    assert count == 2
    assert rendered == (
        "You said:\nWhat should we do?\n\n"
        "Claude responded:\nMake a checklist.\n"
    )


def test_saved_share_html_uses_provider_message_containers_and_omits_hidden_labels():
    saved_html = b"""<!doctype html><html><body>
    <div data-testid="user-message"><div><p>Keep TLS enabled.</p></div></div>
    <div data-testid="assistant-message">
      <h3 class="sr-only">Claude responded: Hidden duplicate heading</h3>
      <div><p>Understood &amp; recorded.</p><pre>verify --strict</pre></div>
    </div></body></html>"""
    rendered, count = render_copied_page_transcript(
        saved_html, "https://claude.ai/share/example"
    )
    assert count == 2
    assert rendered == (
        "You said:\nKeep TLS enabled.\n\n"
        "Claude responded:\nUnderstood & recorded.\n\nverify --strict\n"
    )


def test_saved_share_html_extracts_full_message_when_ui_marks_it_collapsed():
    saved_html = b"""<div data-testid="user-message"><p>Complete message body.</p></div>
    <span>Message collapsed</span><button>Show more</button>
    <div data-testid="assistant-message">reply</div>"""
    rendered, count = render_copied_page_transcript(
        saved_html, "https://claude.ai/share/example"
    )
    assert count == 2
    assert "Message collapsed" not in rendered
    assert "Show more" not in rendered
    assert "Complete message body." in rendered


@pytest.mark.parametrize("copied_page,match", [
    (b"Usage: relay conversation import-transcript\nInvalid value: no labels", "No conversation role labels"),
    (b"You said: prompt\nMessage collapsed Show more\n", "collapsed messages"),
])
def test_page_copy_preparation_rejects_terminal_text_and_collapsed_messages(copied_page, match):
    with pytest.raises(ChatGPTTranscriptError, match=match):
        render_copied_page_transcript(
            copied_page, "https://claude.ai/share/example"
        )


def test_prepare_transcript_cli_creates_file_then_standard_import_accepts_it(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Prepared transcript"]).exit_code == 0
    output = tmp_path / "claude-transcript.labeled.txt"
    copied_page = (
        "Claude\nYou said: Keep this as the constraint.\nCopy\n"
        "Claude responded: Understood.\nCopy\n"
    )
    prepared = runner.invoke(
        app,
        [
            "conversation", "prepare-transcript",
            "-",
            "--source-url", "https://claude.ai/share/prepared",
            "--output", str(output),
        ],
        input=copied_page,
    )
    assert prepared.exit_code == 0, prepared.output
    assert "Labeled transcript created" in prepared.output
    assert output.read_text(encoding="utf-8").startswith("You said:\n")
    imported = runner.invoke(
        app,
        [
            "conversation", "import-transcript", str(output),
            "--source-url", "https://claude.ai/share/prepared",
            "--project", "Prepared transcript",
        ],
    )
    assert imported.exit_code == 0, imported.output
    assert "2 messages written" in imported.output


@pytest.mark.parametrize("url,provider,transcript", [
    (
        "https://claude.ai/share/example", "claude",
        "You said: Please retain this decision.\n\nClaude responded: Understood.\n",
    ),
    (
        "https://gemini.google.com/share/example", "gemini",
        "User:\nPlease retain this decision.\n\nAssistant:\nUnderstood.\n",
    ),
])
def test_provider_neutral_cli_imports_claude_and_gemini_transcripts(
    tmp_path, monkeypatch, url, provider, transcript
):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "data"))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Generic transcript"]).exit_code == 0
    result = runner.invoke(
        app,
        [
            "conversation", "import-transcript", "-",
            "--source-url", url, "--project", "Generic transcript",
        ],
        input=transcript,
    )
    assert result.exit_code == 0, result.output
    assert "1 new, 0 updated, 0 unchanged conversations; 2 messages written" in result.output
    listed = runner.invoke(app, ["conversation", "list", "--project", "Generic transcript"])
    conversation_id = listed.output.split("[")[1].split("]", 1)[0]
    details = runner.invoke(
        app, ["conversation", "show", conversation_id, "--project", "Generic transcript"]
    )
    assert f"Provider: {provider}" in details.output
    assert "Parser version: provider-copied-transcript-v2" in details.output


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
