"""Provider recognition and basic validation for shared conversation URLs.

This module deliberately does not fetch URLs. Network retrieval needs stricter
DNS/IP and redirect checks in addition to the checks performed here.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit


@dataclass(frozen=True)
class SourceMatch:
    platform: str
    canonical_host: str


# Keep host and path rules explicit. These are recognition heuristics, not a
# guarantee that a provider currently exposes the linked conversation publicly.
_PROVIDERS: tuple[tuple[str, frozenset[str], tuple[str, ...]], ...] = (
    ("chatgpt", frozenset({"chatgpt.com", "www.chatgpt.com"}), ("/share/",)),
    ("chatgpt", frozenset({"chat.openai.com"}), ("/share/",)),
    ("claude", frozenset({"claude.ai", "www.claude.ai"}), ("/share/",)),
    ("gemini", frozenset({"gemini.google.com"}), ("/share/",)),
)


def detect_source_url(url: str) -> SourceMatch | None:
    """Return the recognized provider for a supported HTTPS share URL."""
    try:
        parsed = urlsplit(url.strip())
        port = parsed.port
    except (ValueError, AttributeError):
        return None

    if parsed.scheme.lower() != "https" or not parsed.hostname:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    if port not in (None, 443):
        return None

    host = parsed.hostname.lower().rstrip(".")
    path = parsed.path
    for platform, hosts, prefixes in _PROVIDERS:
        if host in hosts and any(path.startswith(prefix) and len(path) > len(prefix) for prefix in prefixes):
            return SourceMatch(platform=platform, canonical_host=host)
    return None
