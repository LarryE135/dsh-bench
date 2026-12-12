"""Bind publication reviews to an exact answer, judgment and signed run."""

from pathlib import Path
from typing import Any
import json

from harness import ed25519
from harness.integrity import canonical_json, sha256_bytes

PURPOSE = "membench-human-review-v1"


def read_reviewer_keys(path: Path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or len(doc) < 2:
        raise ValueError("Provide at least two distinct reviewer identities")
    keys = {}
    for reviewer_id, encoded in doc.items():
        if not reviewer_id.strip() or not isinstance(encoded, str):
            raise ValueError("Invalid reviewer identity")
        key = bytes.fromhex(encoded)
        if not ed25519.valid_public_key(key) or key in keys.values():
            raise ValueError("Each reviewer needs a distinct Ed25519 public key")
        keys[reviewer_id] = key
    return keys


def read_review_signoffs(path: Path):
    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, list) or any(not isinstance(s, dict) for s in doc):
        raise ValueError("Reviewer signoffs must be a JSON array")
    entries = {}
    for signoff in doc:
        challenge = signoff.get("challenge")
        if not isinstance(challenge, dict) or challenge.get("purpose") != PURPOSE:
            raise ValueError("Invalid reviewer challenge")
        key = sha256_bytes(canonical_json(challenge))
        if key in entries:
            raise ValueError("Each challenge must have one signoff record")
        entries[key] = signoff
    return entries


def check_review_queue(queue, *, plugin_id, batch_id, reviewer_keys, signoffs):
    verified = []
    for item in queue:
        challenge: dict[str, Any] = {
            "purpose": PURPOSE, "plugin_id": plugin_id, "batch_id": batch_id, "suite_id": item.suite_id,
            "run_id": item.run_id, "qid": item.qid, "priority": item.priority,
            "answer_sha256": sha256_bytes(item.answer_text.encode("utf-8")),
            "judgment_sha256": item.effective_judgment_sha256,
            "disposition": "approved",
        }
        item.publication_challenge = challenge
        signoff = signoffs.get(sha256_bytes(canonical_json(challenge)))
        if signoff is None:
            continue
        signatures = signoff.get("signatures")
        if not isinstance(signatures, dict) or len(signatures) != 2:
            continue
        expected_ids = None
        if item.arbitration:
            expected_ids = {item.arbitration.get("adjudicator_id"), item.arbitration.get("secondary_adjudicator_id")}
        if expected_ids is not None and set(signatures) != expected_ids:
            continue
        valid = set()
        for reviewer, signature in signatures.items():
            if reviewer not in reviewer_keys or not isinstance(signature, str):
                continue
            try:
                signed = bytes.fromhex(signature)
            except ValueError:
                continue
            if ed25519.verify(reviewer_keys[reviewer], canonical_json(challenge), signed):
                valid.add(reviewer)
        if len(valid) == 2:
            item.publication_reviewed = True
            verified.append(signoff)
    return verified
