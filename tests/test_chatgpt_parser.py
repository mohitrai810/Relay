from pathlib import Path

import pytest

from relay.provider_parsers.chatgpt import ChatGPTParseError, parse_chatgpt_share_page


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
    with pytest.raises(ChatGPTParseError, match="No server-rendered"):
        parse_chatgpt_share_page(b"<html><body><p>Some page text</p></body></html>")
