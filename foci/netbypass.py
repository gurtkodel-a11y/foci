"""
Let Foci's own network fetches reach sites the browser block redirects.

The block works by pointing blocked domains (youtube.com, ...) at 127.0.0.1 in the hosts
file. Foci itself still has to reach YouTube to poll channels and download videos, so inside
Foci processes those names are resolved through real DNS instead, skipping the hosts file.
Browsers and everything else on the machine are unaffected.
"""

from __future__ import annotations

import logging
import socket
import threading
import time

logger = logging.getLogger(__name__)

_TTL_SECONDS = 300

_original_getaddrinfo = socket.getaddrinfo
_bypass: set[str] = set()
_cache: dict[str, tuple[float, list[str]]] = {}
_lock = threading.Lock()
_installed = False


def install(domains: list[str]) -> None:
    """Resolve these domains via DNS, ignoring the hosts file, for this process."""
    global _installed
    with _lock:
        _bypass.clear()
        _bypass.update(d.lower() for d in domains)
        if _bypass and not _installed:
            socket.getaddrinfo = _getaddrinfo
            _installed = True


def uninstall() -> None:
    """Restore normal resolution (used by tests)."""
    global _installed
    with _lock:
        _bypass.clear()
        _cache.clear()
        socket.getaddrinfo = _original_getaddrinfo
        _installed = False


def _dns_lookup(host: str) -> list[str]:
    """A and AAAA records for host from the system's configured DNS servers."""
    import dns.resolver  # noqa: PLC0415

    try:
        resolver = dns.resolver.Resolver()
    except dns.resolver.NoResolverConfiguration:
        resolver = dns.resolver.Resolver(configure=False)
        resolver.nameservers = ["1.1.1.1", "8.8.8.8"]
    resolver.lifetime = 5

    addrs: list[str] = []
    for rtype in ("A", "AAAA"):
        try:
            addrs += [r.address for r in resolver.resolve(host, rtype)]
        except Exception:  # NXDOMAIN, no AAAA, timeout: just skip this family
            continue
    return addrs


def _resolve(host: str) -> list[str]:
    now = time.monotonic()
    with _lock:
        hit = _cache.get(host)
        if hit and now - hit[0] < _TTL_SECONDS:
            return hit[1]
    addrs = _dns_lookup(host)
    # Never hand back loopback: that would just be the block again.
    addrs = [a for a in addrs if not a.startswith("127.") and a != "::1"]
    if addrs:
        with _lock:
            _cache[host] = (now, addrs)
    return addrs


def _getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    if isinstance(host, bytes):
        host = host.decode("ascii", "ignore")
    if isinstance(host, str) and host.lower() in _bypass:
        try:
            addrs = _resolve(host.lower())
            results = []
            for ip in addrs:
                fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
                if family not in (0, fam):
                    continue
                p = int(port) if isinstance(port, (int, str)) and str(port).isdigit() else 0
                sockaddr = (ip, p, 0, 0) if fam == socket.AF_INET6 else (ip, p)
                results.append((fam, type or socket.SOCK_STREAM, proto, "", sockaddr))
            if results:
                return results
        except Exception:
            logger.debug("DNS bypass lookup failed for %s", host, exc_info=True)
    return _original_getaddrinfo(host, port, family, type, proto, flags)
