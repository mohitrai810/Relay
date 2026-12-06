"""Offline TLS integration checks using a test-only private CA and loopback server."""

from pathlib import Path
import socket
import ssl
from threading import Thread

import pytest

from relay.fetcher import _create_ssl_context


FIXTURES = Path(__file__).parent / "fixtures"
CA_BUNDLE = FIXTURES / "relay_test_ca.pem"
SERVER_CERT = FIXTURES / "relay_test_server.pem"
SERVER_KEY = FIXTURES / "relay_test_server_key.pem"


def _tls_probe(client_context: ssl.SSLContext, server_name: str) -> bytes:
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(SERVER_CERT, SERVER_KEY)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    def serve_once():
        try:
            raw_socket, _address = listener.accept()
            with raw_socket, server_context.wrap_socket(raw_socket, server_side=True) as tls:
                tls.sendall(b"ok")
        except Exception:  # A rejected client handshake is expected in negative checks.
            pass

    worker = Thread(target=serve_once, daemon=True)
    worker.start()
    try:
        raw_client = socket.create_connection(listener.getsockname(), timeout=3)
        with client_context.wrap_socket(raw_client, server_hostname=server_name) as client:
            return client.recv(2)
    finally:
        listener.close()
        worker.join(timeout=3)


def test_configured_ca_bundle_verifies_chain_and_hostname(monkeypatch):
    monkeypatch.setenv("RELAY_CA_BUNDLE", str(CA_BUNDLE))

    context = _create_ssl_context()

    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    assert _tls_probe(context, "chatgpt.com") == b"ok"
    with pytest.raises(ssl.SSLCertVerificationError, match="(?i)hostname"):
        _tls_probe(context, "wrong-host.example")


def test_unconfigured_default_roots_do_not_trust_the_test_ca(monkeypatch):
    monkeypatch.delenv("RELAY_CA_BUNDLE", raising=False)
    context = _create_ssl_context()

    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True
    with pytest.raises(ssl.SSLCertVerificationError):
        _tls_probe(context, "chatgpt.com")
