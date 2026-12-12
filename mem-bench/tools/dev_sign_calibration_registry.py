#!/usr/bin/env python3
"""DEV-ONLY — sign a calibration registry with a locally generated Ed25519 key.

    python tools/dev_sign_calibration_registry.py --key-dir ~/.mem-bench-dev-key spec/calibration_registry.json

* Generates (once) a 32-byte seed in --key-dir (must be OUTSIDE the repository), writes
  <registry>.sig and <registry .pub> next to the registry, and prints the public key's SHA-256.
* A registry signed with this key is NOT trusted by the formal gate.  Trust requires a maintainer to add the
  printed SHA-256 to PINNED_REGISTRY_PUBKEY_SHA256 in judges/calibration_registry.py (a reviewed code change).
* Production keys belong on an offline machine; never commit a seed.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from harness import ed25519  # noqa: E402

BANNER = "*** DEV-ONLY SIGNING TOOL — signatures from this key are untrusted unless the key hash is pinned in code ***"


def main() -> int:
    ap = argparse.ArgumentParser(description=BANNER)
    ap.add_argument("registry")
    ap.add_argument("--key-dir", required=True, help="directory OUTSIDE the repo holding dev_ed25519.seed")
    ns = ap.parse_args()
    print(BANNER)
    kd = Path(ns.key_dir).expanduser().resolve()
    try:
        kd.relative_to(ROOT)
        print("[FAIL] --key-dir must be outside the repository")
        return 2
    except ValueError:
        pass
    kd.mkdir(parents=True, exist_ok=True)
    seed_p = kd / "dev_ed25519.seed"
    if not seed_p.exists():
        fd = os.open(str(seed_p), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.write(fd, secrets.token_hex(32).encode())
        os.close(fd)
    seed = bytes.fromhex(seed_p.read_text().strip())
    pub = ed25519.public_key(seed)
    reg = Path(ns.registry)
    body = reg.read_bytes()
    Path(str(reg) + ".sig").write_text(ed25519.sign(seed, body).hex() + "\n", encoding="utf-8")
    reg.with_suffix(".pub").write_text(pub.hex() + "\n", encoding="utf-8")
    print(f"signed {reg} ; public key sha256 = {hashlib.sha256(pub).hexdigest()} (NOT pinned => untrusted)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
