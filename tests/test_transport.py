"""Tests for shared/transport.py: spotting unencrypted, non-local URLs."""

import pytest

from shared.transport import (
    is_loopback_host,
    is_unencrypted_remote_url,
    unencrypted_url_warning,
)


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST", "node.localhost",
                                  "127.0.0.1", "127.1.2.3", "::1", "[::1]"])
def test_loopback_hosts(host):
    assert is_loopback_host(host)


@pytest.mark.parametrize("host", [None, "", "0.0.0.0", "10.0.0.5", "192.168.1.2",
                                  "example.com", "localhost.evil.com", "::"])
def test_non_loopback_hosts(host):
    assert not is_loopback_host(host)


@pytest.mark.parametrize("url", [
    "ws://localhost:8000/ws/node",
    "http://127.0.0.1:8000",
    "http://[::1]:11434",
    "wss://orchestrator.example.com/ws/node",
    "https://orchestrator.example.com",
    "WSS://10.0.0.5/ws/node",
])
def test_safe_urls_give_no_warning(url):
    assert not is_unencrypted_remote_url(url)
    assert unencrypted_url_warning(url, "URL") is None


@pytest.mark.parametrize("url, secure", [
    ("ws://10.0.0.5:8000/ws/node", "wss://"),
    ("http://orchestrator.example.com", "https://"),
    ("HTTP://192.168.1.2:8000", "https://"),
    ("ws://localhost.evil.com/ws/node", "wss://"),
])
def test_unencrypted_remote_urls_warn(url, secure):
    assert is_unencrypted_remote_url(url)
    warning = unencrypted_url_warning(url, "Orchestrator URL")
    assert "not encrypted" in warning and secure in warning and url in warning
