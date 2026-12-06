"""Common contract for provider-specific saved-page parsers."""

from typing import Protocol, runtime_checkable

from relay.normalization import NormalizedConversation


class ProviderParseError(ValueError):
    """A provider response could not be parsed into a conversation."""


@runtime_checkable
class ProviderAdapter(Protocol):
    """Parse one saved response without performing network retrieval."""

    platform: str
    parser_version: str

    def can_handle(self, url: str) -> bool:
        """Return whether this parser supports the URL's provider and route."""

    def parse(self, body: bytes) -> NormalizedConversation:
        """Convert a saved response body into normalized messages."""
