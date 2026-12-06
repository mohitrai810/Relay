import hashlib
import ssl
import socket
from pathlib import Path

import pytest
from sqlalchemy import func, select
from typer.testing import CliRunner

from relay.cli.main import app
from relay.database import get_session_factory, initialize_database
from relay.fetcher import (
    FetchError,
    FetchedPage,
    _create_ssl_context,
    _resolve_public_addresses,
    fetch_shared_page,
)
from relay.models import Conversation, ConversationMessage, ConversationSource, Project, SourceSnapshot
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


def test_default_tls_context_keeps_certificate_and_hostname_verification_enabled(monkeypatch):
    monkeypatch.delenv("RELAY_CA_BUNDLE", raising=False)

    context = _create_ssl_context()

    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_configured_ca_bundle_is_added_without_disabling_verification(monkeypatch):
    calls = []

    class Context:
        verify_mode = ssl.CERT_REQUIRED
        check_hostname = True

        def load_verify_locations(self, *, cafile):
            calls.append(cafile)

    context = Context()
    monkeypatch.setattr("relay.fetcher.ssl.create_default_context", lambda: context)
    monkeypatch.setenv("RELAY_CA_BUNDLE", "C:/approved/corporate-root.pem")

    assert _create_ssl_context() is context
    assert calls == ["C:/approved/corporate-root.pem"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_invalid_ca_bundle_fails_with_actionable_configuration_error(tmp_path, monkeypatch):
    monkeypatch.setenv("RELAY_CA_BUNDLE", str(tmp_path / "missing.pem"))

    with pytest.raises(FetchError, match="readable PEM certificate bundle"):
        _create_ssl_context()


def test_certificate_verification_error_suggests_ca_configuration(monkeypatch):
    class FailingConnection:
        sock = None

        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            raise ssl.SSLCertVerificationError("certificate verify failed")

        def close(self):
            pass

    monkeypatch.delenv("RELAY_CA_BUNDLE", raising=False)
    monkeypatch.setattr(
        "relay.fetcher._resolve_public_addresses",
        lambda *args: [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, ("8.8.8.8", 443))],
    )
    monkeypatch.setattr("relay.fetcher._PinnedHTTPSConnection", FailingConnection)

    with pytest.raises(FetchError, match="set RELAY_CA_BUNDLE.*Verification remains enabled"):
        fetch_shared_page("https://chatgpt.com/share/abc123")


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


def test_source_add_accepts_multiple_urls_and_deduplicates_them(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    first = "https://chatgpt.com/share/first"
    second = "https://claude.ai/share/second"
    third = "https://gemini.google.com/share/third"

    assert runner.invoke(app, ["project", "create", "Bulk import"]).exit_code == 0
    result = runner.invoke(
        app, ["source", "add", first, second, first, third, "--project", "Bulk import"]
    )

    assert result.exit_code == 0, result.output
    assert "Sources: 3 new, 0 already saved" in result.output
    listed = runner.invoke(app, ["source", "list", "--project", "Bulk import"])
    assert listed.exit_code == 0, listed.output
    assert all(url in listed.output for url in (first, second, third))
    assert listed.output.count("[pending]") == 3


def test_source_add_validates_all_urls_before_saving_any(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    valid = "https://chatgpt.com/share/valid"
    invalid = "https://example.com/not-a-share"

    assert runner.invoke(app, ["project", "create", "Atomic bulk import"]).exit_code == 0
    result = runner.invoke(
        app, ["source", "add", valid, invalid, "--project", "Atomic bulk import"]
    )

    assert result.exit_code != 0
    listed = runner.invoke(app, ["source", "list", "--project", "Atomic bulk import"])
    assert listed.exit_code == 0, listed.output
    assert "No sources saved" in listed.output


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

    extracted = runner.invoke(
        app,
        ["memory", "extract", "--include-assistant", "--project", "Parser test"],
    )
    assert extracted.exit_code == 0, extracted.output
    assert "Proposed 2 memory item(s); none were accepted automatically." in extracted.output
    assert "Keep the previous release available." in extracted.output
    again = runner.invoke(
        app,
        ["memory", "extract", "--include-assistant", "--project", "Parser test"],
    )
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
    assert "Last error: Parse failed:" in listed.output


def test_source_fetch_failure_is_persisted_for_review(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Fetch failure"]).exit_code == 0
    assert runner.invoke(
        app,
        ["source", "add", "https://chatgpt.com/share/fetch-failure", "--project", "Fetch failure"],
    ).exit_code == 0

    def fail_fetch(_url):
        raise FetchError("simulated network failure")

    monkeypatch.setattr("relay.cli.main.fetch_shared_page", fail_fetch)
    fetched = runner.invoke(app, ["source", "fetch", "--project", "Fetch failure"])
    assert fetched.exit_code == 1
    assert "simulated network failure" in fetched.output
    listed = runner.invoke(app, ["source", "list", "--project", "Fetch failure"])
    assert listed.exit_code == 0, listed.output
    assert "[fetch_failed]" in listed.output
    assert "Last checked:" in listed.output
    assert "Last error: simulated network failure" in listed.output


def test_source_import_fetches_and_parses_in_one_command(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    fixture = Path(__file__).parent / "fixtures" / "chatgpt_share_synthetic.html"
    body = fixture.read_bytes()
    assert runner.invoke(app, ["project", "create", "One-step import"]).exit_code == 0
    assert runner.invoke(
        app,
        ["source", "add", "https://chatgpt.com/share/one-step", "--project", "One-step import"],
    ).exit_code == 0
    monkeypatch.setattr(
        "relay.cli.main.fetch_shared_page",
        lambda _url: FetchedPage(status_code=200, content_type="text/html", body=body),
    )

    imported = runner.invoke(app, ["source", "import", "--project", "One-step import"])
    assert imported.exit_code == 0, imported.output
    assert "Fetched" in imported.output
    assert "Conversation imported:" in imported.output
    assert "Migrato rollback discussion" in runner.invoke(
        app, ["conversation", "list", "--project", "One-step import"]
    ).output
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        conversation = session.scalar(select(Conversation))
        assert conversation.parser_version == "chatgpt-share-html-v1"
        message_count = session.scalar(select(func.count()).select_from(ConversationMessage))

    repeated = runner.invoke(app, ["source", "import", "--project", "One-step import"])
    assert repeated.exit_code == 0, repeated.output
    assert "already current" in repeated.output
    with Session() as session:
        assert session.scalar(select(func.count()).select_from(Conversation)) == 1
        assert session.scalar(select(func.count()).select_from(ConversationMessage)) == message_count


def test_source_import_skips_providers_without_registered_parsers(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Unsupported import"]).exit_code == 0
    assert runner.invoke(
        app,
        ["source", "add", "https://claude.ai/share/no-parser", "--project", "Unsupported import"],
    ).exit_code == 0

    def unexpected_fetch(_url):
        raise AssertionError("An unsupported provider URL must not be fetched by import")

    monkeypatch.setattr("relay.cli.main.fetch_shared_page", unexpected_fetch)
    result = runner.invoke(app, ["source", "import", "--project", "Unsupported import"])

    assert result.exit_code == 1
    assert "no verified parser is registered" in result.output
    assert "no network requests were made" in result.output
    listed = runner.invoke(app, ["source", "list", "--project", "Unsupported import"])
    assert "[pending]" in listed.output


def test_source_import_processes_supported_links_and_skips_unsupported(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    fixture = Path(__file__).parent / "fixtures" / "chatgpt_share_synthetic.html"
    body = fixture.read_bytes()
    urls = [
        "https://chatgpt.com/share/supported",
        "https://gemini.google.com/share/not-implemented",
    ]
    assert runner.invoke(app, ["project", "create", "Mixed import"]).exit_code == 0
    assert runner.invoke(app, ["source", "add", *urls, "--project", "Mixed import"]).exit_code == 0
    fetched_urls = []

    def fetch(url):
        fetched_urls.append(url)
        return FetchedPage(status_code=200, content_type="text/html", body=body)

    monkeypatch.setattr("relay.cli.main.fetch_shared_page", fetch)
    result = runner.invoke(app, ["source", "import", "--project", "Mixed import"])

    assert result.exit_code == 0, result.output
    assert fetched_urls == [urls[0]]
    assert "Skipping gemini source" in result.output
    conversations = runner.invoke(app, ["conversation", "list", "--project", "Mixed import"])
    assert conversations.exit_code == 0, conversations.output
    assert "2 messages" in conversations.output


def test_conversation_search_is_project_scoped_and_requires_all_terms(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    runner = CliRunner()
    assert runner.invoke(app, ["project", "create", "Search one"]).exit_code == 0
    assert runner.invoke(app, ["project", "create", "Search two"]).exit_code == 0
    initialize_database()
    Session = get_session_factory()
    with Session() as session:
        projects = {project.name: project for project in session.scalars(select(Project)).all()}
        for project, url, content in (
            (projects["Search one"], "https://chatgpt.com/share/search-one", "Verify backup integrity before rollback."),
            (projects["Search two"], "https://chatgpt.com/share/search-two", "Verify backup integrity before restore."),
        ):
            source = ConversationSource(
                project_id=project.id, platform="chatgpt", source_url=url
            )
            session.add(source)
            session.flush()
            conversation = Conversation(source_id=source.id, title="Rollback plan", content_hash="a" * 64)
            session.add(conversation)
            session.flush()
            session.add(ConversationMessage(
                conversation_id=conversation.id, role="assistant",
                content=content, sequence=0,
            ))
        session.commit()

    found = runner.invoke(
        app, ["conversation", "search", "backup rollback", "--project", "Search one"]
    )
    assert found.exit_code == 0, found.output
    assert "Verify backup integrity" in found.output
    assert "message=" in found.output
    absent = runner.invoke(
        app, ["conversation", "search", "backup missing", "--project", "Search one"]
    )
    assert absent.exit_code == 0, absent.output
    assert "No messages" in absent.output
    scoped = runner.invoke(
        app, ["conversation", "search", "backup rollback", "--project", "Search two"]
    )
    assert scoped.exit_code == 0, scoped.output
    assert "No messages" in scoped.output
