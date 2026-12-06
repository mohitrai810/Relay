"""Registry for parsers whose provider page formats are implemented."""

from relay.provider_parsers.base import ProviderAdapter
from relay.provider_parsers.chatgpt_adapter import ChatGPTShareAdapter


_ADAPTERS: tuple[ProviderAdapter, ...] = (ChatGPTShareAdapter(),)


def get_adapter_for_url(url: str) -> ProviderAdapter | None:
    """Return the first implemented parser that recognizes this share URL."""
    return next((adapter for adapter in _ADAPTERS if adapter.can_handle(url)), None)
