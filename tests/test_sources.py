import hashlib
import socket
from pathlib import Path

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import get_session_factory, initialize_database
from relay.fetcher import FetchError, _resolve_public_addresses, fetch_shared_page
from relay.models import Conversation, ConversationSource, SourceSnapshot
from relay.sources import detect_source_url


@pytest.mark.parametrize(
    ("url", "platform"),
    [
        ("https://chatgpt.com/share/abc123", "chatgpt"),
        ("https://chat.openai.com/share/abc123", "chatgpt"),
        ("https://claude.ai/share/abc123", "claude"),
        ("https://gemini.google.com/share/abc123", "gemini"),
    ],
)
def test_detect_supported_share_urls(url, platform):
    match = detect_source_url(url)
    assert match is not None
    assert match.platform == platform


@pytest.mark.parametrize(
    "url",
    [
        "http://chatgpt.com/share/abc123",
        "https://chatgpt.com/other/abc123",
        "https://chatgpt.com.evil.example/share/abc123",
        "https://chatgpt.com:8443/share/abc123",
        "https://user@chatgpt.com/share/abc123",
    ],
)
def test_reject_unsupported_or_unsafe_share_urls(url):
    assert detect_source_url(url) is None


def test_fetch_rejects_private_dns_answers(monkeypatch):
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", 443))
        ],
    )
    with pytest.raises(FetchError, match="non-public IP"):
        _resolve_public_addresses("chatgpt.com", 443)


def test_fetch_refuses_unrecognized_urls_before_network_access(monkeypatch):
    def unexpected_dns(*args, **kwargs):
        raise AssertionError("DNS should not be queried for an unsupported URL")

    monkeypatch.setattr(socket, "getaddrinfo", unexpected_dns)
    with pytest.raises(FetchError, match="not a recognized"):
        fetch_shared_page("http://127.0.0.1/admin")


def test_source_add_deduplicates_and_lists(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    url = "https://chatgpt.com/share/abc123"

    created = runner.invoke(app, ["project", "create", "Migrato"])
    assert created.exit_code == 0, created.output

    first = runner.invoke(app, ["source", "add", url, "--project", "Migrato"])
    assert first.exit_code == 0, first.output
    assert "Source saved:" in first.output

    duplicate = runner.invoke(app, ["source", "add", url, "--project", "Migrato"])
    assert duplicate.exit_code == 0, duplicate.output
    assert "Source already saved:" in duplicate.output

    listed = runner.invoke(app, ["source", "list", "--project", "Migrato"])
    assert listed.exit_code == 0, listed.output
    assert listed.output.count(url) == 1


def test_source_parse_command_imports_fixture_and_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    url = "https://chatgpt.com/share/abc123"
    fixture_path = Path(__file__).parent / "fixtures" / "chatgpt_share_synthetic.html"
    body = fixture_path.read_bytes()

    assert runner.invoke(app, ["project", "create", "Parser test"]).exit_code == 0
    assert runner.invoke(app, ["source", "add", url, "--project", "Parser test"]).exit_code == 0

    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        source = session.scalar(select(ConversationSource))
        session.add(
            SourceSnapshot(
                source_id=source.id,
                content_type="text/html",
                content_hash=hashlib.sha256(body).hexdigest(),
                body=body,
            )
        )
        session.commit()

    imported = runner.invoke(app, ["source", "parse", "--project", "Parser test"])
    assert imported.exit_code == 0, imported.output
    assert "Conversation imported:" in imported.output

    repeated = runner.invoke(app, ["source", "parse", "--project", "Parser test"])
    assert repeated.exit_code == 0, repeated.output
    assert "already current" in repeated.output

    listed = runner.invoke(app, ["conversation", "list", "--project", "Parser test"])
    assert listed.exit_code == 0, listed.output
    assert "Migrato rollback discussion" in listed.output
    assert "2 messages" in listed.output

    with Session() as session:
        conversation = session.scalar(select(Conversation))
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1

    shown = runner.invoke(
        app,
        ["conversation", "show", conversation.id, "--project", "Parser test"],
    )
    assert shown.exit_code == 0, shown.output
    assert "How should rollback work?" in shown.output
    assert "Verify it before switching." in shown.output
    assert "user-1" in shown.output

    extracted = runner.invoke(app, ["memory", "extract", "--project", "Parser test"])
    assert extracted.exit_code == 0, extracted.output
    assert "Proposed 2 memory item(s); none were accepted automatically." in extracted.output
    assert "Keep the previous release available." in extracted.output
    again = runner.invoke(app, ["memory", "extract", "--project", "Parser test"])
    assert again.exit_code == 0, again.output
    assert "Proposed 0 memory item(s)" in again.output


def test_source_parse_returns_failure_for_unrecognized_page(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    url = "https://chatgpt.com/share/unrecognized"
    body = b"<html><head><title>Check out this chat</title></head><body></body></html>"

    assert runner.invoke(app, ["project", "create", "Parse failure"]).exit_code == 0
    assert runner.invoke(
        app, ["source", "add", url, "--project", "Parse failure"]
    ).exit_code == 0
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        source = session.scalar(select(ConversationSource))
        session.add(
            SourceSnapshot(
                source_id=source.id,
                content_type="text/html",
                content_hash=hashlib.sha256(body).hexdigest(),
                body=body,
            )
        )
        session.commit()

    result = runner.invoke(app, ["source", "parse", "--project", "Parse failure"])
    assert result.exit_code == 1
    assert "No transcript markup" in result.output
    assert "page metadata" in result.output
    listed = runner.invoke(app, ["source", "list", "--project", "Parse failure"])
    assert listed.exit_code == 0, listed.output
    assert "[parse_failed]" in listed.output
