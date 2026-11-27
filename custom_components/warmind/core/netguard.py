"""Offline guard: check that the LLM server address stays on your own network."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

LOCAL = "local"
PUBLIC = "public"
UNKNOWN = "unknown"  # the name could not be looked up right now


def address_is_local(address: str) -> bool:
    """True for loopback, private (10.x, 172.16-31.x, 192.168.x, fd00::/8)
    and link-local addresses."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def url_scope(url: str) -> str:
    """Where does the host in ``url`` point: LOCAL, PUBLIC or UNKNOWN?

    PUBLIC if *any* address it resolves to is outside your network. This does
    a DNS lookup, so call it from a worker thread, not the event loop.
    """
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return PUBLIC
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 80)
    except OSError:
        return UNKNOWN
    addresses = {info[4][0] for info in infos}
    if not addresses:
        return UNKNOWN
    return LOCAL if all(address_is_local(a) for a in addresses) else PUBLIC


def url_is_local(url: str) -> bool:
    """Strict form used when you type an address: it must resolve, and only
    to local addresses."""
    return url_scope(url) == LOCAL
