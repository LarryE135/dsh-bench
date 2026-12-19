"""Bearer-token discovery for local mem-lab bridge and proxy services.

ML-F01/F02 made every mem-lab control/data endpoint require a bearer token.
This module lets mem-bench HTTP callers attach that static service token when
they are pointed at a local mem-lab bridge/proxy.  It is intentionally kept
separate from the per-run metering proxy token: values are read from the
dedicated environment variables or owner-only token files written by mem-lab.
"""
from __future__ import annotations

import ipaddress
import os
from pathlib import Path
from typing import Dict, List, Optional
import urllib.parse

TOKEN_ENV_VARS = ("MEM_LAB_BRIDGE_TOKEN", "MEM_BENCH_BRIDGE_TOKEN")
TOKEN_FILE_ENV_VARS = ("MEM_LAB_BRIDGE_TOKEN_FILE", "MEM_BENCH_BRIDGE_TOKEN_FILE")


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _read_token_file(path: Path) -> str:
    try:
        value = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ValueError(f"cannot read bridge token file: {path}: {exc}") from exc
    if not value:
        raise ValueError(f"bridge token file is empty: {path}")
    return value


def _default_token_files(base_url: str) -> List[Path]:
    try:
        parsed = urllib.parse.urlsplit(base_url)
        host, port = parsed.hostname or "", parsed.port
    except ValueError:
        return []
    if not host or port is None or not _is_loopback_host(host):
        return []
    # harness/service_auth.py -> mem-bench/harness -> mem-bench -> repo root
    runs = Path(__file__).resolve().parents[2] / "mem-lab" / "runs"
    if not runs.is_dir():
        return []
    return [
        runs / f"openai-proxy-{port}.token",
        runs / f"pmem-bridge-{port}.token",
        *sorted(runs.glob(f"bridge-*-{port}.token")),
    ]


def resolve_service_token(base_url: str = "") -> Optional[str]:
    """Return the static local-service bearer token, or None when not configured."""
    for name in TOKEN_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    for name in TOKEN_FILE_ENV_VARS:
        raw = os.environ.get(name, "").strip()
        if raw:
            return _read_token_file(Path(raw).expanduser())
    existing = [p for p in _default_token_files(base_url) if p.is_file()]
    if len(existing) == 1:
        return _read_token_file(existing[0])
    return None


def service_auth_headers(base_url: str = "") -> Dict[str, str]:
    token = resolve_service_token(base_url)
    return {"Authorization": f"Bearer {token}"} if token else {}
