"""v0.2.3 sealed-bundle manifest, secret-strength check and formal main-suite gate (N-4 / N-8).

``sealed_manifest.json`` (written next to the sealed main suite by
``datasets/generate_sealed_blueprint.py --bundle-dir``)::

    {"suite_sha256": "<sha256 of main_suite.json bytes>",
     "units": {"migrations/unit_1.json": "<sha256>", ...},
     "sealed": true,
     "generator_version": "mem-bench-sealed-gen/0.2.3",
     "signature": "<hex HMAC-SHA256>"}

``signature`` = HMAC-SHA256(key, canonical JSON of the manifest WITHOUT the ``signature`` key),
canonical JSON = ``json.dumps(obj, sort_keys=True, separators=(",", ":"))`` (ASCII-escaped,
UTF-8 bytes).  The key is the UTF-8 bytes of the environment variable
``MEMBENCH_SEALED_SECRET`` unless passed explicitly.

Public entry points for the harness (exec side):
- :func:`verify_sealed_manifest` — signature + file hashes + ``sealed is True``;
- :func:`check_formal_main_suite` — the formal-run gate for the MAIN suite (sealed flag, split,
  content commitment, manifest).  Returns a list of reasons; empty list == OK.
- :func:`check_secret_strength` — shared with the generator.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Union

SECRET_ENV = "MEMBENCH_SEALED_SECRET"
MANIFEST_NAME = "sealed_manifest.json"
GENERATOR_VERSION = "mem-bench-sealed-gen/0.2.3"
MANIFEST_KEYS = ("suite_sha256", "units", "sealed", "generator_version", "signature")

# Seeds / secrets that appear in the public repository (defaults, docs, tests, demo pools).
PUBLIC_SEEDS = frozenset({
    "SEALED_BLUEPRINT_2026", "SEALED_DEMO_2026", "TEST_PRIVATE_SEED_2026", "SECRET_ALPHA_xyz",
    "totally-different-seed-42", "demo_public_v022_NOT_SEALED", "20261206",
})

PathLike = Union[str, Path]


# ---------------------------------------------------------------------------
# secret strength (N-8)
# ---------------------------------------------------------------------------

def check_secret_strength(secret: Any) -> bytes:
    """Return the HMAC key bytes of a sealed-mode secret or raise ValueError.

    Requirements (≥ 256-bit-class secret, "random-looking"):
    - a ``str`` whose UTF-8 encoding is ≥ 32 bytes (e.g. ``secrets.token_hex(32)`` → 64 hex
      chars, or ``secrets.token_urlsafe(32)``);
    - not one of the public seeds shipped in this repository (``PUBLIC_SEEDS``);
    - ≥ 12 distinct characters, no character above 25 % of the string, Shannon entropy
      ≥ 3.5 bits/char, and no run of the same character longer than 4.
    """
    if not isinstance(secret, str) or not secret:
        raise ValueError("sealed mode needs a secret string (env MEMBENCH_SEALED_SECRET or --secret-file)")
    if secret in PUBLIC_SEEDS or secret.strip() in PUBLIC_SEEDS:
        raise ValueError("sealed mode refuses a public/default seed as secret")
    raw = secret.encode("utf-8")
    if len(raw) < 32:
        raise ValueError(f"sealed secret too short: {len(raw)} bytes < 32 (use e.g. `python -c 'import secrets; print(secrets.token_hex(32))'`)")
    counts = Counter(secret)
    if len(counts) < 12:
        raise ValueError("sealed secret does not look random: fewer than 12 distinct characters")
    if max(counts.values()) > 0.25 * len(secret):
        raise ValueError("sealed secret does not look random: one character dominates")
    ent = -sum((c / len(secret)) * math.log2(c / len(secret)) for c in counts.values())
    if ent < 3.5:
        raise ValueError(f"sealed secret does not look random: entropy {ent:.2f} < 3.5 bits/char")
    if re.search(r"(.)\1{4,}", secret):
        raise ValueError("sealed secret does not look random: long run of one character")
    return raw


def secret_from_env(env: Optional[Mapping[str, str]] = None) -> bytes:
    val = (os.environ if env is None else env).get(SECRET_ENV)
    if val is None:
        raise ValueError(f"{SECRET_ENV} is not set")
    return check_secret_strength(val)


# ---------------------------------------------------------------------------
# manifest
# ---------------------------------------------------------------------------

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_path(path: PathLike) -> str:
    return sha256_bytes(Path(path).read_bytes())


def canonical_manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    body = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _key(key: Optional[Union[bytes, str]]) -> bytes:
    if key is None:
        return secret_from_env()
    if isinstance(key, str):
        return check_secret_strength(key)
    if not isinstance(key, (bytes, bytearray)) or len(key) < 32:
        raise ValueError("manifest key must be >= 32 bytes")
    return bytes(key)


def sign_manifest(manifest: Mapping[str, Any], key: Optional[Union[bytes, str]] = None) -> str:
    return hmac.new(_key(key), canonical_manifest_bytes(manifest), hashlib.sha256).hexdigest()


def build_sealed_manifest(
    suite_path: PathLike,
    unit_paths: Mapping[str, PathLike],
    key: Optional[Union[bytes, str]] = None,
    generator_version: str = GENERATOR_VERSION,
) -> Dict[str, Any]:
    """Manifest over the main suite file and the named unit files (name -> path; the name is the
    bundle-relative POSIX path, e.g. ``migrations/unit_1.json``)."""
    m: Dict[str, Any] = {
        "suite_sha256": sha256_path(suite_path),
        "units": {str(name): sha256_path(p) for name, p in sorted(unit_paths.items())},
        "sealed": True,
        "generator_version": generator_version,
    }
    m["signature"] = sign_manifest(m, key)
    return m


@dataclass
class ManifestVerification:
    ok: bool
    reasons: List[str] = field(default_factory=list)
    manifest: Optional[Dict[str, Any]] = None


def load_manifest(path_or_obj: Union[PathLike, Mapping[str, Any]]) -> Dict[str, Any]:
    if isinstance(path_or_obj, Mapping):
        return dict(path_or_obj)
    return json.loads(Path(path_or_obj).read_text(encoding="utf-8"))


def verify_sealed_manifest(
    manifest: Union[PathLike, Mapping[str, Any]],
    suite_path: Optional[PathLike] = None,
    bundle_root: Optional[PathLike] = None,
    key: Optional[Union[bytes, str]] = None,
    require_units: bool = True,
) -> ManifestVerification:
    """Fail-closed verification. ``manifest`` is a path or a dict; when it is a path and
    ``bundle_root`` is not given, the manifest's directory is the bundle root. Checks:
    exact key set, ``sealed is True``, HMAC signature (key from env when not given), the main
    suite's SHA-256 (``suite_path`` or ``<root>/main_suite.json``), every unit's SHA-256 (paths
    relative to the bundle root), and — with ``require_units`` — at least one unit."""
    reasons: List[str] = []
    try:
        m = load_manifest(manifest)
    except (OSError, ValueError) as exc:
        return ManifestVerification(False, [f"manifest_unreadable:{exc}"])
    if not isinstance(m, dict):
        return ManifestVerification(False, ["manifest_not_object"])
    if set(m) != set(MANIFEST_KEYS):
        reasons.append(f"manifest_keys_mismatch:{sorted(set(m) ^ set(MANIFEST_KEYS))}")
    if m.get("sealed") is not True:
        reasons.append("manifest_not_sealed")
    try:
        k = _key(key)
    except ValueError as exc:
        return ManifestVerification(False, reasons + [f"manifest_key_unavailable:{exc}"], m)
    sig = m.get("signature")
    expect = hmac.new(k, canonical_manifest_bytes(m), hashlib.sha256).hexdigest()
    if not isinstance(sig, str) or not hmac.compare_digest(sig, expect):
        reasons.append("manifest_signature_invalid")
    root: Optional[Path] = Path(bundle_root) if bundle_root is not None else (
        Path(manifest).parent if not isinstance(manifest, Mapping) else None)
    sp = Path(suite_path) if suite_path is not None else (root / "main_suite.json" if root is not None else None)
    if sp is None:
        reasons.append("suite_path_unknown")
    elif not sp.exists():
        reasons.append(f"suite_missing:{sp}")
    elif sha256_path(sp) != m.get("suite_sha256"):
        reasons.append("suite_sha256_mismatch")
    units = m.get("units")
    if not isinstance(units, dict):
        reasons.append("units_not_object")
    else:
        if require_units and not units:
            reasons.append("no_units")
        for name, digest in sorted(units.items()):
            if root is None:
                reasons.append(f"unit_root_unknown:{name}")
                continue
            up = (root / name).resolve()
            try:
                up.relative_to(root.resolve())
            except ValueError:
                reasons.append(f"unit_outside_bundle:{name}")
                continue
            if not up.exists():
                reasons.append(f"unit_missing:{name}")
            elif sha256_path(up) != digest:
                reasons.append(f"unit_sha256_mismatch:{name}")
    return ManifestVerification(not reasons, reasons, m)


# ---------------------------------------------------------------------------
# formal main-suite gate (N-4)
# ---------------------------------------------------------------------------

def suite_content_sha256(suite: Mapping[str, Any]) -> str:
    """Recompute the generator's content commitment over turns/state_chains/questions."""
    body = {"turns": suite.get("turns", []), "state_chains": suite.get("state_chains", []),
            "questions": suite.get("questions", [])}
    return hashlib.sha256(json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()


def check_formal_main_suite(
    suite: Mapping[str, Any],
    suite_path: PathLike,
    manifest_path: Optional[PathLike] = None,
    key: Optional[Union[bytes, str]] = None,
) -> List[str]:
    """Formal-run gate for the MAIN suite. Returns ineligibility reasons ([] == eligible):
    ``sealed is True`` (literally), ``split == "sealed"``, content commitment matches, and a
    valid signed ``sealed_manifest.json`` (default: next to the suite file) whose
    ``suite_sha256`` is this file. A demo / public suite placed anywhere fails here."""
    reasons: List[str] = []
    if suite.get("sealed") is not True:
        reasons.append("main_suite_not_sealed")
    if suite.get("split") != "sealed":
        reasons.append(f"main_suite_split_not_sealed:{suite.get('split')!r}")
    if suite.get("content_sha256") != suite_content_sha256(suite):
        reasons.append("main_suite_content_sha256_mismatch")
    mp = Path(manifest_path) if manifest_path is not None else Path(suite_path).parent / MANIFEST_NAME
    if not mp.exists():
        reasons.append("sealed_manifest_missing")
        return reasons
    ver = verify_sealed_manifest(mp, suite_path=suite_path, key=key)
    reasons.extend(f"sealed_manifest:{r}" for r in ver.reasons)
    return reasons
