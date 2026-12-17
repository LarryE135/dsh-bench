"""Verify evaluator-approved reconciliation of paid API calls against the signed ledger."""

import json
from hashlib import sha256
from math import isfinite

from harness import ed25519
from harness.integrity import canonical_json, sha256_bytes

PURPOSE = "membench-api-billing-v1"


def read_billing_receipts(path, trusted_keys):
    records = json.loads(path.read_bytes())
    if not isinstance(records, list):
        raise ValueError("Billing receipts must be a JSON array")
    verified = {}
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
            raise ValueError("Invalid billing receipt")
        payload = record["payload"]
        if payload.get("purpose") != PURPOSE or payload.get("currency") != "CNY":
            raise ValueError("Billing receipt purpose and currency must match the frozen reporting contract")
        try:
            public_key = bytes.fromhex(record["public_key"])
            signature = bytes.fromhex(record["signature"])
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid billing signature encoding") from exc
        key_id = sha256(public_key).hexdigest()
        if key_id not in trusted_keys or not ed25519.verify(public_key, canonical_json(payload), signature):
            raise ValueError("Billing receipt signer is invalid or untrusted")
        target = tuple(payload.get(field) for field in ("plugin_id", "run_id"))
        if not all(isinstance(value, str) and value.strip() for value in target) or target in verified:
            raise ValueError("Invalid or duplicate billing receipt target")
        verified[target] = record
    return verified


def summarize_receipt(record, ledger, *, run_id, ledger_commitment):
    payload = record["payload"]
    if ledger_commitment is None or payload.get("ledger_commitment") != ledger_commitment:
        raise ValueError("Billing receipt ledger commitment differs from the verified ledger")
    rows = payload.get("calls")
    if not isinstance(rows, list) or not rows:
        raise ValueError("A billing receipt needs at least one paid call")
    # Decoy-stage plugin API calls are real paid upstream calls and are now
    # included in run cost/D (MH-F1); receipts must be able to reconcile them.
    calls = {call.call_id: call for call in ledger.calls
             if call.run_id == run_id and call.provider_request_id and call.call_id}
    paid = {}
    reconciled = set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("call_id"), str):
            raise ValueError("A billing receipt entry requires the ledger call_id")
        call_id = row["call_id"]
        call = calls.get(call_id)
        invoice_ref, amount = row.get("invoice_ref"), row.get("paid_cny")
        if (call_id in paid or not call or row.get("provider_request_id") != call.provider_request_id
                or call.actual_billed_cost_cny is not None or type(amount) not in (int, float)
                or not 0 <= amount < float("inf") or not isinstance(invoice_ref, str) or not invoice_ref.strip()):
            raise ValueError("Invalid, unmapped or duplicate paid call in billing receipt")
        provider_row = (invoice_ref, call.provider_request_id)
        if provider_row in reconciled:
            raise ValueError("A single provider invoice entry cannot be paid twice")
        reconciled.add(provider_row)
        paid[call_id] = amount
    subtotal = sum(paid.values())
    if not isfinite(subtotal):
        raise ValueError("Billing subtotal exceeds the supported range")
    summary = ledger.summarize_run(run_id)
    billing = summary["billing"]
    previously_documented = billing["documented_api_subtotal_cny"]
    if previously_documented is not None:
        subtotal += previously_documented
    count = billing["calls_with_receipts"] + len(paid)
    billing.update(calls_with_receipts=count, documented_api_subtotal_cny=subtotal,
                   receipt_sha256=sha256_bytes(canonical_json(record)))
    billing["api_coverage"] = "all_metered_calls" if count == billing["calls_in_scope"] else "partial_metered_calls"
    return summary
