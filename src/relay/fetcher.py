"""Bounded HTTPS retrieval for recognized public conversation share links."""

from dataclasses import dataclass
import http.client
import ipaddress
import os
import socket
import ssl
import time
from urllib.parse import urlsplit
import re

from relay.sources import detect_source_url


# Public ChatGPT share JSON can be substantially larger than the HTML shell.
# Keep a bounded cap while allowing large, legitimate conversations.
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
CONNECT_TIMEOUT_SECONDS = 10
TOTAL_TIMEOUT_SECONDS = 30


class FetchError(Exception):
    """A share page could not be fetched under Relay's safety rules."""


def _create_ssl_context() -> ssl.SSLContext:
    """Create a verifying context with optional additive corporate CA roots."""
    context = ssl.create_default_context()
    ca_bundle = os.environ.get("RELAY_CA_BUNDLE", "").strip()
    if ca_bundle:
        try:
            context.load_verify_locations(cafile=ca_bundle)
        except (OSError, ssl.SSLError, ValueError) as exc:
            raise FetchError(
                "RELAY_CA_BUNDLE must point to a readable PEM certificate bundle. "
                "TLS certificate verification remains enabled."
            ) from exc
    if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
        raise FetchError("TLS certificate and hostname verification must remain enabled.")
    return context


@dataclass(frozen=True)
class FetchedPage:
    status_code: int
    content_type: str
    body: bytes


def _resolve_public_addresses(host: str, port: int):
    try:
        records = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise FetchError(f"Could not resolve provider host: {exc}") from exc

    addresses = []
    for family, socktype, proto, _canonname, sockaddr in records:
        try:
            address = ipaddress.ip_address(sockaddr[0])
        except ValueError as exc:
            raise FetchError("Provider DNS returned an invalid IP address.") from exc
        if not address.is_global:
            raise FetchError("Provider DNS resolved to a non-public IP address.")
        addresses.append((family, socktype, proto, sockaddr))

    if not addresses:
        raise FetchError("Provider host did not resolve to an IP address.")
    return addresses


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection that connects to a previously validated DNS answer."""

    def __init__(self, host, port, address_record, *, timeout, context):
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._address_record = address_record

    def connect(self):
        family, socktype, proto, sockaddr = self._address_record
        sock = socket.socket(family, socktype, proto)
        sock.settimeout(self.timeout)
        try:
            sock.connect(sockaddr)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except Exception:
            sock.close()
            raise


def fetch_shared_page(url: str) -> FetchedPage:
    """Fetch a provider share page with pinned public DNS and bounded content.

    Redirects are intentionally refused: a redirect target must be reviewed by
    the provider adapter and pass the same allowlist and DNS checks first.
    """
    cleaned = url.strip()
    match = detect_source_url(cleaned)
    if match is None:
        raise FetchError("URL is not a recognized HTTPS conversation share link.")

    parsed = urlsplit(cleaned)
    host = parsed.hostname.lower().rstrip(".")
    port = parsed.port or 443
    context = _create_ssl_context()
    addresses = _resolve_public_addresses(host, port)
    connection = _PinnedHTTPSConnection(
        host,
        port,
        addresses[0],
        timeout=CONNECT_TIMEOUT_SECONDS,
        context=context,
    )
    # ChatGPT's public share page is now a client shell. Its own public share
    # endpoint returns the conversation as ordinary JSON, so prefer it while
    # retaining the HTML path for older deployments/providers.
    chatgpt_match = re.match(r"^/share/([A-Za-z0-9-]+)$", parsed.path or "")
    is_chatgpt = host in {"chatgpt.com", "www.chatgpt.com", "chat.openai.com"} and chatgpt_match
    request_target = (
        f"/backend-api/share/{chatgpt_match.group(1)}" if is_chatgpt else (parsed.path or "/")
    )
    if parsed.query:
        request_target += f"?{parsed.query}"

    started = time.monotonic()
    try:
        connection.request(
            "GET",
            request_target,
            headers={
                "Host": host,
                "User-Agent": "Relay/0.1 (public share retrieval)",
                "Accept": "application/json,text/html,application/xhtml+xml",
                "Accept-Encoding": "identity",
                "Connection": "close",
            },
        )
        response = connection.getresponse()
        if response.status in (301, 302, 303, 307, 308):
            raise FetchError("Provider redirected this link; redirects are not followed.")
        if response.status != 200:
            raise FetchError(f"Provider returned HTTP {response.status} {response.reason}.")

        content_type = response.getheader("Content-Type", "").split(";", 1)[0].strip().lower()
        allowed_types = {"text/html", "application/xhtml+xml"}
        if is_chatgpt:
            allowed_types |= {"application/json", "text/json"}
        if content_type not in allowed_types:
            raise FetchError(f"Expected a share document, received '{content_type or 'unknown'}'.")

        length = response.getheader("Content-Length")
        if length:
            try:
                if int(length) > MAX_RESPONSE_BYTES:
                    raise FetchError("Share response exceeds Relay's 8 MiB response limit.")
            except ValueError as exc:
                raise FetchError("Provider returned an invalid Content-Length header.") from exc

        chunks = []
        size = 0
        while True:
            remaining = TOTAL_TIMEOUT_SECONDS - (time.monotonic() - started)
            if remaining <= 0:
                raise FetchError("Share page retrieval exceeded Relay's 30 second limit.")
            if connection.sock is not None:
                connection.sock.settimeout(min(CONNECT_TIMEOUT_SECONDS, remaining))
            chunk = response.read1(min(64 * 1024, MAX_RESPONSE_BYTES + 1 - size))
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise FetchError("Share response exceeds Relay's 8 MiB response limit.")
            chunks.append(chunk)

        return FetchedPage(200, content_type, b"".join(chunks))
    except FetchError:
        raise
    except ssl.SSLCertVerificationError as exc:
        raise FetchError(
            "TLS certificate verification failed. If this network uses approved TLS "
            "inspection, set RELAY_CA_BUNDLE to the organization's PEM CA bundle. "
            "Verification remains enabled."
        ) from exc
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        raise FetchError(f"Secure retrieval failed: {exc}") from exc
    finally:
        connection.close()
