"""
Transport security helpers.

Traffic between clients, the orchestrator and nodes carries prompts,
results and API keys. On localhost that is fine in plain text; over any
real network it must be encrypted (https:// / wss://). Clients already
speak TLS (httpx and websockets handle https:// and wss:// natively), so
these helpers only spot the dangerous case: an unencrypted URL pointing
somewhere other than this machine. See docs/SECURITY.md, "Encryption in
transit".
"""

import ipaddress
from typing import Optional
from urllib.parse import urlsplit

_UNENCRYPTED_SCHEMES = {"http", "ws"}


def is_loopback_host(host: Optional[str]) -> bool:
    """True when host is this machine (localhost or a loopback address)."""
    if not host:
        return False
    host = host.strip("[]").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_unencrypted_remote_url(url: str) -> bool:
    """True when url is plain http:// or ws:// to a host that is not this machine."""
    parts = urlsplit(url)
    return parts.scheme.lower() in _UNENCRYPTED_SCHEMES and not is_loopback_host(parts.hostname)


def unencrypted_url_warning(url: str, what: str) -> Optional[str]:
    """A warning message if url is unencrypted and not local, else None."""
    if not is_unencrypted_remote_url(url):
        return None
    secure = {"http": "https", "ws": "wss"}[urlsplit(url).scheme.lower()]
    return (
        f"{what} {url} is not encrypted and is not on this machine. "
        f"Prompts, results and API keys will cross the network in plain text. "
        f"Use {secure}:// (see docs/SECURITY.md, 'Encryption in transit')."
    )
