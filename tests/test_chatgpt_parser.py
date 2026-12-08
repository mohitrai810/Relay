from pathlib import Path

import pytest

from relay.provider_parsers.chatgpt import ChatGPTParseError, parse_chatgpt_share_page


def test_chatgpt_backend_share_json_is_normalized():
    body = b'''{"title":"API share","linear_conversation":[{"message":{"id":"u1","author":{"role":"user"},"content":{"parts":["Hello"]}}},{"message":{"id":"a1","author":{"role":"assistant"},"content":{"parts":["Hi there"]}}}]}'''
    conversation = parse_chatgpt_share_page(body)
    assert conversation.title == "API share"
    assert [(m.role, m.content) for m in conversation.messages] == [("user", "Hello"), ("assistant", "Hi there")]


FIXTURE = Path(__file__).parent / "fixtures" / "chatgpt_share_synthetic.html"


def test_parses_role_marked_messages_from_offline_fixture():
    conversation = parse_chatgpt_share_page(FIXTURE.read_bytes())

    assert conversation.title == "Migrato rollback discussion"
    assert [message.role for message in conversation.messages] == ["user", "assistant"]
    assert [message.sequence for message in conversation.messages] == [0, 1]
    assert conversation.messages[0].content == "How should rollback work?"
    assert conversation.messages[1].content == (
        "Keep the previous release available.\nVerify it before switching."
    )
    assert conversation.messages[1].parent_provider_message_id == "user-1"
    assert "Unrelated navigation" not in conversation.messages[0].content
    assert "unrelated" not in conversation.messages[1].content.lower()


def test_parser_fails_closed_when_role_markers_are_missing():
    with pytest.raises(ChatGPTParseError, match="No transcript markup"):
        parse_chatgpt_share_page(b"<html><body><p>Some page text</p></body></html>")


def test_metadata_only_share_page_has_actionable_diagnostic():
    page = b"""<html><head><meta property='og:title' content='Check out this chat'>
    <meta property='og:site_name' content='ChatGPT'></head><body><a>Log in</a></body></html>"""

    with pytest.raises(ChatGPTParseError) as error:
        parse_chatgpt_share_page(page)

    assert "page metadata" in str(error.value)
    assert "does not execute page scripts" in str(error.value)
    assert "local export JSON" in str(error.value)


def test_parses_browser_saved_rendered_message_markers():
    page = b"""
    <html><head><title>Shared chat</title></head><body>
      <nav>Unrelated navigation</nav>
      <div data-testid="user-message"><p>Keep the CSV input unchanged.</p></div>
      <div data-testid="assistant-message"><p>Use a preview before writing output.</p></div>
    </body></html>
    """

    conversation = parse_chatgpt_share_page(page)

    assert [message.role for message in conversation.messages] == ["user", "assistant"]
    assert conversation.messages[0].content == "Keep the CSV input unchanged."
    assert conversation.messages[1].content == "Use a preview before writing output."
