"""Signed calibration registry (R-07, v0.2.3).

The formal calibration gate no longer trusts editable JSON.  It requires:

* ``spec/calibration_registry.json``      — registry body (entries below), any bytes;
* ``spec/calibration_registry.json.sig``  — detached Ed25519 signature over those exact bytes (hex);
* ``spec/calibration_registry.pub``       — the 32-byte Ed25519 public key (hex) that made the signature;
* the SHA-256 of the raw public key pinned by the evaluator at launch or in this module.

Keep the launch configuration under the evaluator's control. A registry and its adjacent public key cannot designate
their own trust root. Development signing keys are for protocol tests.

Registry entry fields (all required):
  pack_sha256, pack_path (relative to the repo root or absolute), kappa, sample_size,
  gold_class_counts {pass, fail}, judge_engine, judge_model, judge_model_version, judge_parser_version,
  judge_temperature, answer_model,
  judge_prompts_sha256, label_origin, formal_eligible (JSON true for formal use)
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from harness import ed25519
from judges.calibration import FROZEN_KAPPA_GATE_THRESHOLD

ROOT = Path(__file__).resolve().parent.parent
REGISTRY_PATH = ROOT / "spec" / "calibration_registry.json"
MIN_CALIBRATION_ITEMS = 50
REGISTRY_VERSION = "mb-calib-registry-v1"

# SHA-256 (hex) of trusted raw 32-byte Ed25519 public keys.  EMPTY in this snapshot: no maintainer key registered.
PINNED_REGISTRY_PUBKEY_SHA256: FrozenSet[str] = frozenset()

JUDGE_ID_FIELDS = ("judge_engine", "judge_model", "judge_model_version", "judge_parser_version",
                   "judge_temperature", "answer_model")
_REQUIRED = ("pack_sha256", "pack_path", "kappa", "sample_size", "gold_class_counts", *JUDGE_ID_FIELDS,
             "judge_prompts_sha256", "label_origin", "formal_eligible")


def _sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with Path(p).open("rb") as fh:
        for c in iter(lambda: fh.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def load_verified_registry(registry_path: Optional[Path] = None,
                           pinned: Optional[FrozenSet[str]] = None) -> Tuple[Optional[List[Dict[str, Any]]], Optional[str]]:
    """Return (entries, None) when the registry signature verifies under a pinned key, else (None, reason)."""
    rp = Path(registry_path or REGISTRY_PATH)
    sig_p, pub_p = Path(str(rp) + ".sig"), rp.with_suffix(".pub")
    pinned = PINNED_REGISTRY_PUBKEY_SHA256 if pinned is None else pinned
    if not pinned:
        return None, "calibration authority public-key fingerprint is not pinned"
    for p in (rp, sig_p, pub_p):
        if not p.exists():
            return None, f"calibration registry file missing: {p.name}"
    try:
        pub = bytes.fromhex(pub_p.read_text(encoding="utf-8").strip())
        sig = bytes.fromhex(sig_p.read_text(encoding="utf-8").strip())
    except ValueError:
        return None, "calibration registry key/signature is not hex"
    if hashlib.sha256(pub).hexdigest() not in pinned:
        return None, "calibration registry public key is not pinned by the evaluator"
    body = rp.read_bytes()
    if not ed25519.verify(pub, body, sig):
        return None, "calibration registry signature invalid"
    try:
        reg = json.loads(body.decode("utf-8"))
    except Exception as exc:
        return None, f"calibration registry unreadable: {exc}"
    if not isinstance(reg, dict) or reg.get("registry_version") != REGISTRY_VERSION or not isinstance(reg.get("entries"), list):
        return None, "calibration registry has wrong version or no entries"
    return [e for e in reg["entries"] if isinstance(e, dict)], None


def _resolve_pack(entry: Dict[str, Any]) -> Path:
    p = Path(str(entry.get("pack_path", "")))
    return p if p.is_absolute() else ROOT / p


def validate_entry(entry: Dict[str, Any]) -> Optional[str]:
    missing = [k for k in _REQUIRED if k not in entry]
    if missing:
        return f"registry entry missing fields {missing}"
    if not all(isinstance(entry[k], str) and entry[k].strip() for k in ("judge_model_version", "judge_parser_version")):
        return "Register the calibrated judge deployment revision and parser version"
    if entry["formal_eligible"] is not True:
        return "registry entry requires formal_eligible=true"
    try:
        kappa = float(entry["kappa"])
        n = int(entry["sample_size"])
        cc = entry["gold_class_counts"]
        n_pass, n_fail = int(cc["pass"]), int(cc["fail"])
    except Exception:
        return "registry entry has malformed kappa/sample_size/gold_class_counts"
    if not FROZEN_KAPPA_GATE_THRESHOLD <= kappa <= 1:
        return f"registered kappa {kappa} outside [{FROZEN_KAPPA_GATE_THRESHOLD}, 1]"
    if n < MIN_CALIBRATION_ITEMS or n_pass + n_fail != n:
        return f"registered sample size {n} < {MIN_CALIBRATION_ITEMS} or class counts inconsistent"
    if min(n_pass, n_fail) <= 0:
        return "registered gold labels must have two positive class counts"
    pack = _resolve_pack(entry)
    if not pack.is_file():
        return f"registered calibration pack file not found: {entry.get('pack_path')}"
    if _sha256_file(pack) != entry["pack_sha256"]:
        return "registered calibration pack sha256 does not match the file on disk"
    return None


def validate_formal_registration(entry, *, environment_sha256, endpoint_sha256):
    if entry.get("judge_environment_sha256") != environment_sha256:
        return "registered judge environment differs from the local environment"
    if entry.get("judge_endpoint_sha256") != endpoint_sha256:
        return "registered judge endpoint differs from the current endpoint"
    pack = json.loads(_resolve_pack(entry).read_text(encoding="utf-8"))
    items = pack.get("items", [])
    origin = pack.get("label_origin")
    if (not isinstance(origin, str) or not origin.strip() or origin in ("synthetic_smoke_fixture", "unknown")
            or origin != entry.get("label_origin")):
        return "registered pack must identify independently obtained labels"
    if not isinstance(items, list) or any(
        not isinstance(item, dict) or type(item.get("gold_strict_pass")) is not bool
        or not isinstance(item.get("qid"), str) or not item["qid"].strip() for item in items
    ):
        return "registered calibration items must have explicit binary labels and identities"
    if len({item["qid"] for item in items}) != len(items):
        return "registered calibration item IDs must be distinct"
    passes = sum(item["gold_strict_pass"] for item in items)
    if (len(items) != entry.get("sample_size")
            or entry.get("gold_class_counts") != {"pass": passes, "fail": len(items) - passes}):
        return "signed calibration counts disagree with the pack"
    return None


def find_entry(entries: List[Dict[str, Any]], ident: Dict[str, Any], prompts_sha: str,
               pack_sha: Optional[str] = None) -> Optional[Dict[str, Any]]:
    for e in entries:
        if pack_sha is not None and e.get("pack_sha256") != pack_sha:
            continue
        if all(e.get(k) == ident.get(k) for k in JUDGE_ID_FIELDS) \
                and e.get("judge_prompts_sha256") == prompts_sha:
            return e
    return None


def registered_pack_shas(registry_path: Optional[Path] = None, pinned: Optional[FrozenSet[str]] = None) -> Dict[str, Dict[str, Any]]:
    entries, _ = load_verified_registry(registry_path, pinned)
    return {str(e["pack_sha256"]): e for e in (entries or []) if e.get("pack_sha256")}
