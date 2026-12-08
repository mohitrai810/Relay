"""Adapter for ChatGPT's currently supported server-rendered share markup."""

from relay.normalization import NormalizedConversation
from relay.provider_parsers.base import ProviderAdapter
from relay.provider_parsers.chatgpt import parse_chatgpt_share_page
from relay.sources import detect_source_url


class ChatGPTShareAdapter:
    platform = "chatgpt"
    # Keep the persisted parser identity stable: JSON is an additional input
    # format for the same normalized ChatGPT share conversation.
    parser_version = "chatgpt-share-html-v1"

    def can_handle(self, url: str) -> bool:
        match = detect_source_url(url)
        return match is not None and match.platform == self.platform

    def parse(self, body: bytes) -> NormalizedConversation:
        return parse_chatgpt_share_page(body)
