"""Verify an existing local result without importing or executing the evaluated plugin."""
from collections import Counter
import hmac
import json
import os
from pathlib import Path
import re

from harness.integrity import (HARNESS_KEY_FILE_ENV, HARNESS_SECRET_ENV, ManifestIntegrityError,
                               RunManifest, canonical_json, default_key_file, derive_key, mac_hex, sha256_path)
from harness.metering_proxy import LedgerUnreadableError, MeteringLedger
from scoring.models import AnswerSample, FailureType, QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


BASES = ("smoke_leaderboard", "formal_leaderboard", "formal_evaluation_status")


def require(value, message):
    if not value:
        raise ManifestIntegrityError(message)


def receipt(root, base, results):
    hashes = {ext: sha256_path(root / f"{base}.{ext}") for ext in ("json", "md", "html")}
    manifests = {r["result_directory"]: sha256_path(root / r["result_directory"] / "00_run_manifest.json")
                 for r in results}
    body = {"format": "mb-local-receipt-v1", "report": base, "files": hashes, "manifests": manifests}
    return {**body, "mac": mac_hex(derive_key("local-receipt-v1"), canonical_json(body))}


def _verify_run(root, manifest, run_id, price_table, attribution):
    binding = manifest.binding
    ledger_path = root / run_id / "05_metering_ledger.jsonl"
    batch = binding.get("batch_id")
    key = (derive_key("formal-ledger", batch, manifest.plugin_id, run_id) if batch
           else derive_key("ledger", manifest.plugin_id, run_id))
    ledger = MeteringLedger.from_file(price_table, ledger_path, mac_key=key)
    count, head = ledger.head()
    require(manifest.digest_of(ledger_path) == f"ledger:{count}:{head}", f"{run_id}: ledger head mismatch")
    plan = binding["cost_question_plan"]
    require(set(ledger.completed_suites(run_id)) == set(plan), f"{run_id}: ledger suite coverage mismatch")
    counts, known = Counter(), Counter()
    for suite, qids in plan.items():
        file_tag = re.sub(r"[^\w.-]", "_", suite)
        file = root / run_id / f"{file_tag}__04_judgments.jsonl"
        require(manifest.digest_of(file), f"{run_id}: unsigned effective verdicts")
        seen = set()
        with file.open(encoding="utf-8") as stream:
            for line in stream:
                row = json.loads(line)
                sample = row["sample"]
                qid = row["qid"]
                require(row["suite_id"] == suite and qid not in seen and sample["qid"] == qid
                        and sample["run_id"] == run_id and sample["is_planned"], f"{run_id}: verdict identity mismatch")
                seen.add(qid)
                sample["failure_type"] = FailureType(sample["failure_type"])
                sample["question_type"] = QuestionType(sample["question_type"])
                verdict = evaluate_valid_and_strict_pass(AnswerSample(**sample))
                if verdict.is_strict_pass:
                    known["strict_pass"] += 1
                elif verdict.audit_missing:
                    known["audit_missing_unadjudicated"] += 1
                elif verdict.infra_failure:
                    known["infra_failure_rerun"] += 1
                elif not verdict.is_valid_response:
                    known["system_or_format_failure"] += 1
                counts.update(strict_passes=int(verdict.is_strict_pass), valid_responses=int(verdict.is_valid_response),
                              scheduled_questions=1, planned_questions=int(not verdict.infra_failure))
        require(seen == set(qids), f"{run_id}: verdicts do not cover frozen plan")
    # Verdicts alone cannot distinguish the three execution stages of a valid but wrong answer.
    stages = {"state_write_or_update_failure", "retrieval_miss_or_noise", "generation_or_boundary_failure"}
    require(isinstance(attribution, dict)
            and all(type(n) is int and n >= 0 for n in attribution.values())
            and sum(attribution.values()) == counts["scheduled_questions"]
            and Counter({k: v for k, v in attribution.items() if k not in stages}) == known,
            f"{run_id}: attribution mismatch")
    return counts


def verify_report(path: Path, price_table: Path):
    root, base = path.resolve().parent, path.stem
    require(base in BASES and path.suffix == ".json", "Supply a generated leaderboard or status JSON file")
    if not os.environ.get(HARNESS_SECRET_ENV):
        require(Path(os.environ.get(HARNESS_KEY_FILE_ENV) or default_key_file()).is_file(),
                "Original evaluator key not available; run verification on the evaluation host")
    try:
        saved = json.loads((root / f"{base}.receipt.json").read_bytes())
        board = json.loads(path.read_bytes())
        results = board["results"]
        require(results and all(Path(r["result_directory"]).name == r["result_directory"]
                                and (root / r["result_directory"]).resolve().parent == root for r in results),
                "Invalid result directories")
        expected = receipt(root, base, results)
        require(hmac.compare_digest(canonical_json(saved), canonical_json(expected)), "Report receipt mismatch")
        total = Counter()
        for report in results:
            pid = report["plugin"]["plugin_id"]
            directory = root / report["result_directory"]
            manifest = RunManifest.load(directory, pid)
            require(sha256_path(price_table) == manifest.binding["price_table_sha256"], "Price table mismatch")
            for rel, commitment in manifest.artifacts.items():
                if not commitment.startswith("ledger:"):
                    manifest.verify_file(directory / rel)
            counts, combined = Counter(), Counter()
            runs = report["diagnostics"]["attribution_by_run"]
            planned = [f"run_{i + 1}" for i in range(manifest.binding["run_plan"]["runs"])]
            require(isinstance(runs, dict) and set(runs) == set(planned), f"{pid}: attribution runs mismatch")
            for run_id in planned:
                counts.update(_verify_run(directory, manifest, run_id, price_table, runs[run_id]))
                combined.update(runs[run_id])
            require(all(type(report["raw_metrics"][k]) is int and report["raw_metrics"][k] == n
                        for k, n in counts.items()), f"{pid}: summary count mismatch")
            summary = report["error_attribution"]
            require(isinstance(summary, dict) and all(type(n) is int for n in summary.values())
                    and summary == dict(combined), f"{pid}: attribution mismatch")
            total.update(counts)
        return {"systems": len(results), "batch_status": board["batch_status"], **total}
    except (OSError, ValueError, TypeError, AttributeError, KeyError, LedgerUnreadableError) as exc:
        raise ManifestIntegrityError(f"Cannot verify {base}: {exc}") from exc
