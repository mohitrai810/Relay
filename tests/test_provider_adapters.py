from pathlib import Path

from relay.provider_parsers.base import ProviderAdapter
from relay.provider_parsers.chatgpt_adapter import ChatGPTShareAdapter
from relay.provider_parsers.registry import get_adapter_for_url


FIXTURE = Path(__file__).parent / "fixtures" / "chatgpt_share_synthetic.html"


def test_chatgpt_adapter_matches_only_supported_chatgpt_share_routes():
    adapter = ChatGPTShareAdapter()

    assert isinstance(adapter, ProviderAdapter)
    assert adapter.can_handle("https://chatgpt.com/share/fixture")
    assert not adapter.can_handle("https://claude.ai/share/fixture")
    assert adapter.parser_version == "chatgpt-share-html-v1"


def test_registry_registers_only_verified_parser_formats():
    assert get_adapter_for_url("https://chatgpt.com/share/fixture").platform == "chatgpt"
    assert get_adapter_for_url("https://claude.ai/share/fixture") is None
    assert get_adapter_for_url("https://gemini.google.com/share/fixture") is None
    assert get_adapter_for_url("http://chatgpt.com/share/fixture") is None


def test_adapter_normalizes_saved_chatgpt_response():
    adapter = get_adapter_for_url("https://chatgpt.com/share/fixture")
    conversation = adapter.parse(FIXTURE.read_bytes())

    assert conversation.title == "Migrato rollback discussion"
    assert [message.role for message in conversation.messages] == ["user", "assistant"]
