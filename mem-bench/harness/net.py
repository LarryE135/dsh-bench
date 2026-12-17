"""Loopback-safe HTTP helpers (H-20).

Every harness-internal HTTP call targets 127.0.0.1 / localhost (plugin bridge, metering proxy,
install probes, judge proxy).  urllib's default opener honours HTTP(S)_PROXY, so with Clash or a
corporate proxy set those calls were sent to the proxy and failed (403 etc.).  Loopback targets
therefore always go through an opener with ``ProxyHandler({})``.  Non-loopback targets keep the
default opener (upstream forwarding *should* honour the operator's proxy settings).

Private-network plugin hosts (docker service names, 10.x, 192.168.x) are NOT loopback: they go through the operator's
HTTP(S)_PROXY unless listed in NO_PROXY (urllib honours NO_PROXY) — see docs/LIVE_EVAL_RUNBOOK.md.
"""

from __future__ import annotations

import ipaddress
import socket
import urllib.parse
import urllib.request
from typing import Any, Union

_LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}

_loopback_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _host_is_local(host: str) -> bool:
    h = host.strip("[]").lower().rstrip(".")
    if not h:
        return False
    # MH-F6: only an explicit, exact loopback name qualifies.  A suffix such as ``evil.localhost`` or
    # ``localhost.attacker`` is an ordinary DNS name (it may resolve to a public address), so it must NOT
    # bypass the operator's proxy.  Everything else goes through the strict IP parser below.
    if h in _LOOPBACK_NAMES:
        return True
    if "%" in h:  # IPv6 zone id only; a percent sign in a DNS name is not a loopback spelling
        if ":" not in h:
            return False
        h = h.split("%", 1)[0]
        if not h:
            return False
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        # R-14: legacy IPv4 spellings urllib/socket still connect to: "127.1", "0", "2130706433", "0x7f.1"
        try:
            ip = ipaddress.ip_address(socket.inet_aton(h))
        except (OSError, ValueError):
            return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_loopback or ip.is_unspecified


def is_loopback_url(url: str) -> bool:
    """True for every spelling of a local host: localhost(.), 127.0.0.0/8 incl. 127.1 / 2130706433, ::1,
    ::ffff:127.0.0.1, 0 / 0.0.0.0 / :: (connect() to the unspecified address reaches the local host).

    MH-F6: the decision is made on the parsed hostname only; arbitrary ``*.localhost`` names and
    look-alikes such as ``127.0.0.1.attacker`` are NOT loopback."""
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return False
    return _host_is_local(host)


def urlopen(req: Union[str, urllib.request.Request], timeout: float = 30.0) -> Any:
    """Drop-in replacement for urllib.request.urlopen that bypasses proxies for loopback targets."""
    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    if is_loopback_url(url):
        return _loopback_opener.open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)
