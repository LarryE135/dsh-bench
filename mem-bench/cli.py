"""Command-line entrypoint for Universal Memory System Benchmark (harness v0.2.8, rubric v0.2.1).

Supports zero-source-edit onboarding of real plugins via:
  --adapter module.path:ClassName   (repeatable; dynamically loads any MemoryPluginAdapter)
  --plugin-url http://127.0.0.1:19100 --plugin-id dsh-memory [--state-mapping path/to/mapping.json]
And live HTTP LLM judge injection via:
  --judge-url http://127.0.0.1:18900 [--judge-model gpt-4o] [--answer-model gpt-4o-mini]
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import tempfile
import unittest
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from adapters.base import MemoryPluginAdapter, RawEvidenceTurn, RetrievedChunk
from adapters.baselines import (
    FaultSimulationAdapter,
    FullStateMemoryAdapter,
    NoMemoryWindowAdapter,
    StandardRAGAdapter,
)
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from harness.plugin_isolation import PluginRPCError, SubprocessPluginAdapter
from harness.advanced_audits import (
    run_budget_frontier_audit,
    run_multiparty_attribution_audit,
    run_procedural_memory_audit,
)
from harness.concurrency_audit import run_concurrent_isolation_audit, run_mixed_isolation_audit
from harness.billing_receipts import read_billing_receipts
from harness.dataset_io import DatasetIntegrityError, read_dataset, validate_replay_suite, verify_public_datasets
from harness.dataset_audit import audit_dataset_file, audit_main_dataset
from harness.dataset_io import sha256_file, validate_formal_workload, verify_sha256_manifest, write_text_lf
from harness.integrity import ManifestIntegrityError, verify_sealed_bundle
from harness.pipeline import (
    HARNESS_VERSION,
    BenchmarkPipeline,
    atomic_write_json,
    leaderboard_basename,
    read_jsonl,
    render_leaderboard_markdown,
)
from judges import calibration_registry as calreg
from harness.preflight import run_preflight, check_adapter_contract
from harness.diagnostics import diagnostic_detail, markdown_cell
from harness.lifecycle import run_lifecycle_audit
from harness.verification import receipt, verify_report
from harness.report_html import render_leaderboard_html
from harness.resource_monitor import ResourceMonitor
from harness.install_attestation import read_install_matrices, verified_install_matrix
from harness.publication import (
    attach_cost_config, comparison_permissions, judge_configuration, prepare_judging_pass, public_result,
    register_batch_failure,
)
from harness.run_identity import build_digest, digest
from harness.review_publication import read_review_signoffs, read_reviewer_keys
from harness.security_poison_audit import run_memory_poison_audit
from harness.span_scaling import run_span_scaling_benchmark
from harness.stress_audits import run_cascading_invalidation_audit, run_order_bias_audit
from judges.calibration import FROZEN_KAPPA_GATE_THRESHOLD, compute_cohens_kappa
from judges.evaluators import OfflineAnswerAndJudgeEngine, QuestionSpec
from judges.llm_judge import HTTPJudgeEngineAdapter, JudgeParseError, compute_judge_prompts_sha256
from scoring.bootstrap import paired_bootstrap_compare
from scoring.models import AnswerSample, FailureType, QualificationStatus, QuestionType
from scoring.strict_pass import evaluate_valid_and_strict_pass


VALID_CANONICAL_STATES = {"current", "historical", "conflicted", "retracted", "forgotten"}


def _load_frozen_state_mapping(mp_path: str) -> Optional[dict[str, str]]:
    """Load a frozen state mapping JSON (either a full state_mapping.schema.json contract with
    `state_semantics` or a flat `{internal_state: canonical_state}` dict) and validate canonical values.
    """
    raw = json.loads(Path(mp_path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"State mapping file must contain a JSON object: {mp_path}")
    if isinstance(raw.get("snapshot_interface"), dict) and raw["snapshot_interface"].get("mode") == "unavailable_blackbox":
        return None
    if "state_semantics" in raw:
        mapping = raw["state_semantics"]
        if not isinstance(mapping, dict):
            raise ValueError(f"'state_semantics' in {mp_path} must be a JSON object")
    else:
        mapping = raw
    if not mapping:
        raise ValueError(f"State mapping in {mp_path} is empty")
    for k, v in mapping.items():
        if not isinstance(k, str) or not isinstance(v, str) or v not in VALID_CANONICAL_STATES:
            raise ValueError(
                f"Invalid state mapping entry {k!r}: {v!r} in {mp_path}; "
                f"expected canonical state in {sorted(VALID_CANONICAL_STATES)}"
            )
    return dict(mapping)


def _load_python_adapter(import_path: str) -> MemoryPluginAdapter:
    """Dynamically import a MemoryPluginAdapter subclass from 'module.path:ClassName'."""
    if ":" not in import_path:
        raise ValueError(f"Adapter spec must be 'module.path:ClassName', got: {import_path}")
    mod_name, cls_name = import_path.split(":", 1)
    mod = importlib.import_module(mod_name)
    cls = getattr(mod, cls_name, None)
    if not callable(cls):
        raise ValueError(f"Cannot find adapter class {import_path}")
    instance = cls()
    if not callable(getattr(instance, "metadata", None)):
        raise ValueError(f"{import_path} must provide metadata()")
    return instance


def _module_root_for(import_path: str, search_paths: Optional[List[str]] = None) -> Optional[str]:
    """Directory that must be on the child's sys.path for `module.path:Class` (without importing it)."""
    import importlib.util
    mod_name = import_path.split(":", 1)[0]
    if mod_name == "adapters" or mod_name.startswith("adapters."):
        return None  # shipped protocol package is staged into the sandbox by the isolation layer
    top = mod_name.split(".")[0]
    for sp in search_paths or []:
        if (Path(sp) / f"{top}.py").exists() or (Path(sp) / top).is_dir():
            return None  # already provided via --plugin-path
    spec = importlib.util.find_spec(top)
    if spec is None:
        raise ValueError(f"Cannot locate plugin module {mod_name!r} (add its directory with --plugin-path)")
    if spec.submodule_search_locations:
        return str(Path(list(spec.submodule_search_locations)[0]).resolve().parent)
    if spec.origin:
        return str(Path(spec.origin).resolve().parent)
    return None


def _resolve_adapters(args: argparse.Namespace, cleanup: Optional[ExitStack] = None,
                      storage_parent: Optional[Path] = None) -> List[Tuple[MemoryPluginAdapter, Optional[str]]]:
    """Resolve user-specified --adapter (in-process, smoke only) / --plugin-subprocess (out-of-process) /
    --plugin-url (HTTP) targets."""
    resolved: List[Tuple[MemoryPluginAdapter, Optional[str]]] = []

    for spec in getattr(args, "adapter", None) or []:
        print(f"[NON-FORMAL] --adapter {spec} runs IN-PROCESS (smoke only; reports carry formal_eligible=false).")
        ad_inproc = _load_python_adapter(spec)
        if cleanup is not None and callable(getattr(ad_inproc, "close", None)):
            cleanup.callback(ad_inproc.close)
        try:
            root = _module_root_for(spec, [str(Path(p).resolve()) for p in (getattr(args, "plugin_path", None) or [])])
            setattr(ad_inproc, "_cli_plugin_paths", [str(Path(p).resolve()) for p in (getattr(args, "plugin_path", None) or [])] + ([root] if root else []))
        except ValueError:
            pass
        resolved.append((ad_inproc, spec))

    for spec in getattr(args, "plugin_subprocess", None) or []:
        paths = [str(Path(p).resolve()) for p in (getattr(args, "plugin_path", None) or [])]
        root = _module_root_for(spec, paths)
        if root and root not in paths:
            paths.append(root)
        if any(Path(p).resolve() == ROOT for p in paths):
            print(f"[WARN] plugin path for {spec} is the harness repo itself; the child can import harness modules.")
        penv = {}
        for item in getattr(args, "plugin_env", None) or []:
            key, sep, value = item.partition("=")
            if not sep or not key.strip() or key in penv:
                raise ValueError("Use unique --plugin-env KEY=VALUE entries")
            penv[key] = value
        ad = SubprocessPluginAdapter(spec, plugin_paths=paths, jail=getattr(args, "plugin_jail", "auto") or "auto",
                                     extra_env=penv, prelaunch_checks=getattr(args, '_prelaunch_checks', None),
                                     prelaunch_attestation=getattr(args, '_prelaunch_attestation', None),
                                     storage_dir=str(storage_parent / str(len(resolved))) if storage_parent else None)
        if cleanup is not None:
            cleanup.callback(ad.close)
        if not ad.jailed:
            print(f"[WARN] {spec}: plain subprocess without OS isolation; trusted smoke tests only.")
        setattr(ad, "_cli_plugin_paths", paths)
        resolved.append((ad, spec))

    plugin_url = getattr(args, "plugin_url", None)
    if plugin_url:
        pid = getattr(args, "plugin_id", None) or "custom-http-plugin"
        mapping = None
        mp_path = getattr(args, "state_mapping", None)
        if mp_path:
            mapping = _load_frozen_state_mapping(mp_path)
        ad = HTTPDSHPluginAdapter(
            plugin_id=pid,
            name=pid,
            version=getattr(args, "plugin_version", "0.1.0"),
            commit_hash=getattr(args, "plugin_commit", "unpinned"),
            base_url=plugin_url,
            frozen_state_mapping=mapping,
        )
        resolved.append((ad, None))

    return resolved


def _resolve_judge_engine(args: argparse.Namespace):
    judge_url = getattr(args, "judge_url", None)
    if judge_url:
        return HTTPJudgeEngineAdapter(
            proxy_base_url=judge_url,
            answer_model=getattr(args, "answer_model", "frozen-answer-model-v1"),
            judge_model=getattr(args, "judge_model", "frozen-judge-model-v1"),
            judge_model_version=getattr(args, "judge_model_version", None),
            strict_parse=not getattr(args, "judge_lenient", False),
            max_retries=getattr(args, "judge_retry", 2),
        )
    return OfflineAnswerAndJudgeEngine()


def _add_adapter_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--adapter", action="append", default=[],
                   help="DEV/SMOKE ONLY: load adapter 'module.path:ClassName' in-process (refused in formal mode)")
    p.add_argument("--plugin-subprocess", action="append", default=[],
                   help="Run adapter 'module.path:ClassName' OUT-OF-PROCESS in the namespace jail (formal-eligible only with attested isolation)")
    p.add_argument("--plugin-path", action="append", default=[],
                   help="Directory to put on the subprocess plugin's sys.path (repeatable; mounted read-only in the jail)")
    p.add_argument("--plugin-env", action="append", default=[],
                   help="KEY=VALUE passed to the jailed subprocess plugin's environment (e.g. MB_PLUGIN_SERVE for "
                        "adapters.plugins.jailed_http_bridge:JailedHTTPBridge)")
    p.add_argument("--plugin-jail", choices=["auto", "require", "off"], default="auto",
                   help="Namespace jail for --plugin-subprocess (R-01): auto (default), require, off (never formal)")
    p.add_argument("--plugin-url", default=None,
                   help="Connect a live HTTP DSH plugin via HTTPDSHPluginAdapter (e.g. http://127.0.0.1:19100)")
    p.add_argument("--plugin-id", default="custom-http-plugin",
                   help="Plugin ID when using --plugin-url (e.g. dsh-memory)")
    p.add_argument("--plugin-version", default="0.1.0", help="Plugin version metadata for --plugin-url")
    p.add_argument("--plugin-commit", default="unpinned", help="Pinned 40-char commit SHA for --plugin-url")
    p.add_argument("--state-mapping", default=None,
                   help="Path to frozen state_mapping.json for --plugin-url (omit for blackbox track)")


def _add_judge_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--judge-url", default=None,
                   help="OpenAI-compatible proxy URL to inject HTTPJudgeEngineAdapter instead of offline judge")
    p.add_argument("--judge-model", default="frozen-judge-model-v1", help="Judge model name for --judge-url")
    p.add_argument("--judge-model-version", help="Expected resolved judge deployment revision for both steps (required for formal calibration and evaluation)")
    p.add_argument("--answer-model", default="frozen-answer-model-v1", help="Answer model name for --judge-url")
    p.add_argument("--judge-retry", type=int, default=2,
                   help="Retries on LLM judge parse errors before failing (default: 2)")
    p.add_argument("--calibration-registry", type=Path, help="Evaluator-owned signed calibration registry")
    p.add_argument("--calibration-trust-sha256", action="append", default=[],
                   type=_key_fingerprint,
                   help="Independently supplied SHA-256 of an authorized raw Ed25519 public key (repeatable)")
    p.add_argument("--judge-lenient", action="store_true",
                   help="Smoke only: allow embedded JSON extraction. Invalid reviews invalidate the batch (exit 4).")


def cmd_verify_run(args):
    counts = verify_report(args.report, ROOT / "spec/price_table_v1.json")
    print("[Integrity OK]", json.dumps(counts, ensure_ascii=False))
    return 0


def cmd_self_test(args):
    """Exercise a clean, local harness. No provider, plugin credentials or installation required."""
    pre = run_preflight(ROOT, FullStateMemoryAdapter())
    if not pre.passed:
        print("[FAIL]", pre.errors)
        return 1
    if cmd_verify_fixtures(args):
        return 1
    from harness.lab_cli import run_check
    if run_check(args):
        return 1
    positive = run_lifecycle_audit(FullStateMemoryAdapter(), cases=2)
    negative = run_lifecycle_audit(NoMemoryWindowAdapter(), cases=2)
    if not positive["passed"] or negative["passed"] or negative["by_stage"]["forget"]["inconclusive"] != 2:
        print("[FAIL] Lifecycle control mismatch")
        return 1
    import secrets
    from unittest.mock import patch
    # No persistent key or inherited upstream in a disposable offline self-test.
    with tempfile.TemporaryDirectory(prefix="mb-selftest-") as temp, patch.dict(os.environ, {
        "MEMBENCH_HARNESS_SECRET": secrets.token_hex(32), "MEMBENCH_PLUGIN_UPSTREAM": "",
        "MEMBENCH_PLUGIN_UPSTREAM_KEY": "",
    }):
        target = ["--runs-dir", temp, "--runs", "1", "--bootstrap", "10", "--no-real-install-smoke"]
        result = main(["eval", *target])
        if result:
            return result
        report = Path(temp) / "smoke_leaderboard.json"
        counts = verify_report(report, ROOT / "spec/price_table_v1.json")
        systems = {r["plugin"]["plugin_id"]: r for r in json.loads(report.read_bytes())["results"]}
        if (counts["systems"] != 5 or counts["scheduled_questions"] != 250 or
                systems["ref-full-state-memory"]["raw_metrics"]["strict_passes"] != 50 or
                systems["baseline-no-memory"]["scores"]["B"] != 0 or
                systems["sim-fault-blackbox"]["scores"]["A"] != "未测" or
                systems["sim-fault-leaky"]["primary_status"] != "风险降级"):
            print("[FAIL] Unexpected baseline or control result")
            return 1
    print("[PASS] Offline self-test: preflight, fixtures, lifecycle controls, 250 judgments and signed ledgers.")
    return 0


def cmd_verify_fixtures(_args: argparse.Namespace) -> int:
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests" / "fixtures_v021"))
    res = unittest.TextTestRunner(verbosity=2).run(suite)
    return 0 if res.wasSuccessful() else 1


def paired_pass_comparison(report, anchor, iterations):
    """Pool planned question/run counts inside shared, independently resampled fact groups."""
    left, right = report["paired_plan_counts"], anchor["paired_plan_counts"]
    def plan(mp):
        return {sid: {gid: c[1] for gid, c in groups.items()} for sid, groups in mp.items()}
    if plan(left) != plan(right):
        raise ValueError("Paired comparison requires identical frozen plans")
    def rate(mp, payload, index):
        cells = [mp[sid][gid] for sid, pairs in payload.items() for gid, _ in pairs]
        return sum(c[index] for c in cells) / sum(c[1] for c in cells)
    groups = {sid: list(rows) for sid, rows in left.items()}
    original = {sid: [(g, g) for g in rows] for sid, rows in groups.items()}
    return asdict(paired_bootstrap_compare(
        report["plugin"]["plugin_id"], anchor["plugin"]["plugin_id"], "strict_pass_rate(%) [main+audit]",
        groups, lambda p: 100 * rate(left, p, 0), lambda p: 100 * rate(right, p, 0),
        rate(left, original, 2), rate(right, original, 2), iterations=iterations))


def _normalize_floats(obj: Any) -> Any:
    """Round floats to 6 decimal places for cross-platform JSON reproducibility (N22)."""
    if isinstance(obj, float):
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _normalize_floats(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_normalize_floats(v) for v in obj]
    return obj


MIN_CALIBRATION_ITEMS = calreg.MIN_CALIBRATION_ITEMS


def _judge_identity(engine: Any) -> Dict[str, Any]:
    return {
        "judge_engine": type(engine).__name__,
        "judge_model": getattr(engine, "judge_model", None),
        "judge_model_version": getattr(engine, "judge_model_version", None),
        "judge_parser_version": getattr(engine, "parser_version", None),
        "judge_temperature": getattr(engine, "temperature", None),
        "answer_model": getattr(engine, "answer_model", None),
    }


def _key_fingerprint(value: str) -> str:
    if len(value) != 64 or any(c not in "0123456789abcdefABCDEF" for c in value):
        raise argparse.ArgumentTypeError("Expected a 64-digit SHA-256 fingerprint")
    return value.lower()


def _calibration_authority(args):
    registry = getattr(args, "calibration_registry", None)
    fingerprints = getattr(args, "calibration_trust_sha256", ())
    return registry or calreg.REGISTRY_PATH, frozenset(fingerprints or calreg.PINNED_REGISTRY_PUBKEY_SHA256)


def _check_calibration_gate(cal_path: Path, judge_engine: Any, registry_path: Optional[Path] = None,
                            pinned: Optional[frozenset] = None, *, bind_registry: bool = False) -> Optional[str]:
    """Return None if the formal calibration gate binds to the current judge, else the failure message.

    The Ed25519-signed calibration registry must use a public key independently pinned by the evaluator.
    The registered entry must match the current judge engine/model/
    temperature/answer model and full prompt hash, carry kappa >= frozen threshold on >= 50 two-class items, and
    point to a calibration pack file whose sha256 matches.  The runs-dir report must agree with that entry.
    """
    # Necessary (never sufficient) report-level conditions first: the runs-dir report is an editable file.
    if not cal_path.exists():
        return f"Calibration gate required but {cal_path} not found. Run `cli.py calibrate-judge` first."
    cal_rep = json.loads(cal_path.read_text(encoding="utf-8"))
    if cal_rep.get("gate_passed") is not True or cal_rep.get("formal_gate_eligible") is not True:
        return (
            f"Calibration gate not formally eligible in {cal_path} "
            f"(gate_passed={cal_rep.get('gate_passed')}, formal_gate_eligible={cal_rep.get('formal_gate_eligible')}, "
            f"label_origin={cal_rep.get('label_origin')}, reasons={cal_rep.get('formal_gate_ineligible_reasons')}); refusing formal evaluation."
        )
    if cal_rep.get("judge_prompts_sha256") != compute_judge_prompts_sha256():
        return (f"Calibration report judge_prompts_sha256 mismatch: report={cal_rep.get('judge_prompts_sha256')} "
                f"vs current={compute_judge_prompts_sha256()}.")
    if not isinstance(judge_engine, HTTPJudgeEngineAdapter):
        return f"Formal gate requires the calibrated HTTP LLM judge; current engine={type(judge_engine).__name__}."
    if not judge_engine.strict_parse or not judge_engine.judge_model_version:
        return "Formal evaluation requires --judge-model-version and strict parsing."
    entries, err = calreg.load_verified_registry(registry_path, pinned)
    if err:
        return f"Calibration registry not trusted: {err}."
    if bind_registry:
        if cal_rep.get("label_origin") == "synthetic_smoke_fixture":
            return "The bundled synthetic fixture only qualifies for diagnostic calibration."
        if cal_rep.get("calibration_registry_sha256") != sha256_file(registry_path or calreg.REGISTRY_PATH):
            return "Calibration report is not bound to the current signed registry."
        if cal_rep.get("parse_error_count") != 0 or cal_rep.get("engine_parse_failures") != 0:
            return "Formal calibration requires zero parsing failures."
    ident = _judge_identity(judge_engine)
    prompts_sha = compute_judge_prompts_sha256()
    entry = calreg.find_entry(entries or [], ident, prompts_sha, cal_rep.get("calibration_pack_sha256"))
    if entry is None:
        if calreg.find_entry(entries or [], ident, prompts_sha):
            return "Calibration report pack sha256 is not the registered pack for this judge."
        return (f"No signed calibration registry entry matches {ident} "
                f"and judge_prompts_sha256={prompts_sha[:12]}… (judge_model mismatch / judge_temperature mismatch / "
                f"answer_model mismatch / prompt change).")
    bad = calreg.validate_entry(entry)
    if bad:
        return f"Signed calibration registry entry rejected: {bad}."
    if cal_rep.get("calibration_pack_sha256") != entry["pack_sha256"]:
        return "Calibration report pack sha256 is not the registered pack for this judge."
    if cal_rep.get("observed_judge_version") != judge_engine.judge_model_version or cal_rep.get("judge_parse_mode") != "strict":
        return "Calibration report lacks matching observed deployment revision or strict parsing evidence."
    for k in calreg.JUDGE_ID_FIELDS:
        if cal_rep.get(k) != ident[k]:
            return f"Calibration report {k} mismatch: report={cal_rep.get(k)!r} vs current={ident[k]!r}."
    if cal_rep.get("judge_prompts_sha256") != prompts_sha:
        return "Calibration report judge_prompts_sha256 mismatch."
    kap = (cal_rep.get("calibration") or {}).get("cohens_kappa")
    if type(kap) not in (int, float) or not FROZEN_KAPPA_GATE_THRESHOLD <= kap <= 1:
        return f"Calibration report kappa {kap} outside [{FROZEN_KAPPA_GATE_THRESHOLD}, 1]."
    if bind_registry:
        judge_config = judge_configuration(ROOT, judge_engine)
        issue = calreg.validate_formal_registration(
            entry, environment_sha256=judge_config["environment_sha256"],
            endpoint_sha256=judge_config["endpoint_sha256"],
        )
        if issue:
            return f"Signed calibration registration rejected: {issue}."
        reviews = cal_rep.get("deployment_reviews")
        expected = dict.fromkeys(("judge_step1", "judge_step2"), judge_engine.judge_model_version)
        if (cal_rep.get("judge_environment_sha256") != judge_config["environment_sha256"]
                or cal_rep.get("judge_endpoint_sha256") != judge_config["endpoint_sha256"]
                or cal_rep.get("gold_class_counts") != entry["gold_class_counts"]
                or abs(kap - float(entry["kappa"])) > 1e-12
                or not isinstance(reviews, list) or len(reviews) != entry["sample_size"]
                or any(not review.get("attempts") or review["attempts"][-1].get("accepted") is not True
                       or review["attempts"][-1].get("versions") != expected for review in reviews)):
            return "Calibration report does not match the signed run settings, labels, or observed deployments."
        judge_engine.calibration_commitments = {
            "registry_sha256": cal_rep["calibration_registry_sha256"],
            "pack_sha256": entry["pack_sha256"],
            "trusted_key_sha256": sorted(pinned if pinned is not None else calreg.PINNED_REGISTRY_PUBKEY_SHA256),
        }
    return None


def _main_suite_sealed_flag(path: Path) -> bool:
    """R-08: formal main suites must declare the JSON literal `"sealed": true` (in addition to manifest attestation)."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8")).get("sealed") is True
    except Exception:
        return False


def _render_status(rep: Dict[str, Any]) -> str:
    return rep["primary_status"] if rep.get("formal_eligible") else f"{rep['primary_status']}(非正式)"


def _plugin_artifact_digests(values, plugin_ids, custom_ids):
    values = [values] if isinstance(values, str) else values or []
    artifacts = {}
    for value in values:
        plugin, separator, sha256 = value.partition("=")
        if not separator:
            if len(custom_ids) != 1:
                raise ValueError("Use PLUGIN_ID=SHA256 when there is more than one candidate")
            plugin, sha256 = custom_ids[0], value
        if plugin not in plugin_ids or plugin in artifacts:
            raise ValueError(f"Unknown or repeated plugin ID in --plugin-sha256: {plugin}")
        try:
            artifacts[plugin] = _key_fingerprint(sha256)
        except argparse.ArgumentTypeError as exc:
            raise ValueError(str(exc)) from exc
    return artifacts


def _archive_formal_board(runs_dir, basename="formal_leaderboard"):
    from uuid import uuid4

    files = [runs_dir / f"{basename}.{ext}" for ext in ("json", "md", "html", "receipt.json")]
    existing = [path for path in files if path.is_file()]
    if existing:
        archive = runs_dir / "_previous_reports" / uuid4().hex
        archive.mkdir(parents=True)
        for path in existing:
            path.replace(archive / path.name)


def _compare_batch(reports, reference, iterations, *, formal, pending_review):
    for report in reports:
        attach_cost_config(report, reference)
    paired = []
    for report in reports:
        permissions = comparison_permissions(report, reference, formal=formal)
        report["comparison_to_reference"] = permissions
        if pending_review:
            report["formal_eligible"] = False
            report["formal_ineligible_reasons"].append("batch_human_review_pending")
        if formal and (pending_review or not permissions["can_compare_overall_leaderboard"]):
            report.update(can_rank_overall=False, can_recommend=False)
            if report["primary_status"] == QualificationStatus.RECOMMENDABLE.value:
                report["primary_status"] = (
                    QualificationStatus.PENDING_REVIEW_DISPUTE.value if pending_review
                    else QualificationStatus.DISPLAY_ONLY.value
                )
        if report is not reference and permissions["can_compare_quality_only"] and not pending_review:
            paired.append(paired_pass_comparison(report, reference, iterations))
    return paired


def cmd_smoke_test(args: argparse.Namespace) -> int:
    with ExitStack() as cleanup:
        return _run_evaluation(args, cleanup)


def _run_evaluation(args: argparse.Namespace, cleanup: ExitStack) -> int:
    runs_dir = Path(args.runs_dir) if getattr(args, "runs_dir", None) else (ROOT / "runs")
    if args.bootstrap is None:
        args.bootstrap = 10000 if args.formal or (args.suite and not args.skip_calibration_gate) else 1000
    runs_dir.mkdir(parents=True, exist_ok=True)
    if args.runs < 1 or args.bootstrap < 2:
        print("[FAIL] Evaluation requires at least one run and two bootstrap draws")
        return 2
    suite_path = Path(args.suite) if getattr(args, "suite", None) else None

    judge_engine = _resolve_judge_engine(args)

    # v0.2.2 (H-02/J-01): formal mode = --formal, or a custom --suite without the dev-only skip flag.
    formal = bool(getattr(args, "formal", False) or (suite_path is not None and not getattr(args, "skip_calibration_gate", False)))
    previous_board = runs_dir / ("formal_evaluation_status.json" if formal else "smoke_leaderboard.json")
    if (args.resume or args.rejudge_only) and previous_board.is_file():
        if json.loads(previous_board.read_text(encoding="utf-8")).get("batch_status") == "infrastructure_failure_rerun_required":
            print("[FAIL] This batch was invalidated by an infrastructure failure. Use a fresh runs directory.")
            return 4
    if formal and (args.runs < 3 or args.bootstrap != 10000):
        print("[WARN] Formal rehearsal only: publication requires at least 3 runs and exactly 10000 bootstrap draws.")
    if formal and (getattr(args, "adapter", None) or []):
        print("[FAIL] Formal mode refuses in-process --adapter plugins (they share the harness process and can read gold). "
              "Use --plugin-subprocess module:Class.")
        return 2
    if formal and getattr(args, "plugin_jail", "auto") == "off":
        print("[FAIL] Formal mode refuses --plugin-jail off (isolation must be attested).")
        return 2
    if formal and getattr(args, "plugin_url", None):
        print("[FAIL] Formal mode refuses --plugin-url: the harness cannot attest the isolation of an externally started "
              "HTTP plugin (R-01). Run it as --plugin-subprocess inside the harness jail.")
        return 2
    enforce_cal_gate = bool(getattr(args, "require_calibration_gate", False) or formal)
    if enforce_cal_gate:
        if formal and isinstance(judge_engine, HTTPJudgeEngineAdapter):
            judge_engine.require_supported_fact_links()
        registry, pinned = _calibration_authority(args)
        calibration_path = runs_dir / "judge_calibration_report.json"
        err = _check_calibration_gate(calibration_path, judge_engine, registry, pinned, bind_registry=formal)
        if err:
            print(f"[FAIL] {err}")
            return 1

    migration_paths = None
    audit_path = None
    sealed_root = getattr(args, "sealed_root", None)
    sealed_att = None
    if sealed_root:
        sroot = Path(sealed_root)
        if (sroot / "SHA256SUMS.json").exists():
            # legacy per-bundle checksums, still fail-closed when present; the HMAC-signed sealed_manifest.json is
            # written after SHA256SUMS.json by the generator and verified separately (v0.2.3 merge fix)
            verify_sha256_manifest(sroot, ignore_names=("sealed_manifest.json",))
        migration_paths = sorted((sroot / "migrations").glob("unit_*.json")) or None
        audits = sorted((sroot / "audit").glob("*.json"))
        audit_path = audits[0] if audits else None
        # R-08: provenance comes ONLY from the HMAC-signed sealed manifest (SEALED_MANIFEST_INTERFACE.md)
        sealed_att, sealed_problems = verify_sealed_bundle(sroot, ROOT / "datasets", extra_files=[suite_path] if suite_path else [])
        if sealed_att is None:
            print(f"[{'FAIL' if formal else 'WARN'}] sealed bundle not attested: {sealed_problems}")
            if formal:
                return 2
    if formal:
        if sealed_att is None:
            print("[FAIL] Formal mode requires --sealed-root with a valid signed sealed_manifest.json (R-08).")
            return 2
        main_p = suite_path if suite_path is not None else (Path(sealed_root) / "main_suite.json")
        from harness.integrity import attested_sealed
        if not attested_sealed(sealed_att, main_p):
            print(f"[FAIL] Formal mode: main suite {main_p} is not attested by the sealed manifest (sealed must be true).")
            return 2
        # v0.2.3 merge: one main-suite gate (scoring/sealed_manifest.py) — sealed:true, split "sealed",
        # content commitment, signed manifest next to the suite.
        from scoring.sealed_manifest import check_formal_main_suite
        try:
            _ms = read_dataset(main_p)
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] Formal mode: main suite {main_p} unreadable: {exc}")
            return 2
        _ms_reasons = check_formal_main_suite(_ms if isinstance(_ms, dict) else {}, main_p) if isinstance(_ms, dict) \
            else ["main_suite_not_object"]
        if _ms_reasons:
            print(f"[FAIL] Formal mode: main suite {main_p} fails the sealed main-suite gate: {_ms_reasons}")
            return 2
        if not migration_paths or len(migration_paths) != 4 or len(audits) != 1 or not audit_path:
            print("[FAIL] Formal evaluation requires four signed migration units and one cross-subject audit suite")
            return 2
        if not all(attested_sealed(sealed_att, path) for path in [audit_path, *migration_paths]):
            print("[FAIL] Incomplete sealed workload attestation")
            return 2
        from scoring.sealed_manifest import suite_content_sha256
        frozen_suites = [_ms]
        for path, split in [(audit_path, "sealed_audit"), *((p, "sealed_migration") for p in migration_paths)]:
            doc = read_dataset(path)
            if (doc.get("sealed") is not True or doc.get("split") != split or not doc.get("questions")
                    or doc.get("content_sha256") != suite_content_sha256(doc)):
                print(f"[FAIL] Missing or invalid {split} content commitment in {path}")
                return 2
            frozen_suites.append(doc)
        if not audit_dataset_file(main_p).formal_independence_ready:
            print("[FAIL] Main dataset failed the formal independence audit")
            return 2
        validate_formal_workload(frozen_suites)
        suite_path = main_p
        if not getattr(args, 'answer_model_version', None):
            print('[FAIL] Formal evaluation requires --answer-model-version for checkpoint reuse')
            return 2
        args.plugin_jail = "require"
    model_profile = None
    if getattr(args, "model_profile", None):
        model_profile = json.loads(Path(args.model_profile).read_text(encoding="utf-8"))

    upstream = getattr(args, "plugin_upstream", None) or os.environ.get("MEMBENCH_PLUGIN_UPSTREAM")
    if formal and not upstream:
        print("[FAIL] Configure the plugin model upstream with --plugin-upstream")
        return 2
    if upstream:
        from harness.metering_proxy import validate_upstream_base_url
        try:
            validate_upstream_base_url(upstream)
        except (OSError, ValueError) as exc:
            print(f"[FAIL] Plugin upstream configuration: {exc}")
            return 2
    monitor_path = getattr(args, "resource_monitor", None)
    resource_monitor = None
    if monitor_path is not None:
        try:
            if not getattr(args, "plugin_subprocess", None):
                raise ValueError("Resource monitoring expects --plugin-subprocess candidates")
            if getattr(args, "plugin_resources", None):
                raise ValueError("Choose the evaluator's monitor or disclose candidate resource declarations")
            resource_monitor = ResourceMonitor(monitor_path)
        except (OSError, ValueError) as exc:
            print(f"[FAIL] Resource monitor configuration: {exc}")
            return 2
    reviewer_keys = {}
    review_signoffs = {}
    try:
        if getattr(args, "reviewer_keys", None):
            reviewer_keys = read_reviewer_keys(args.reviewer_keys)
        if getattr(args, "review_signoffs", None):
            if not reviewer_keys:
                raise ValueError("--review-signoffs requires --reviewer-keys")
            review_signoffs = read_review_signoffs(args.review_signoffs)
    except (OSError, ValueError) as exc:
        print(f"[FAIL] Reviewer configuration: {exc}")
        return 2
    if formal and not reviewer_keys:
        print("[FAIL] Register independent reviewers with --reviewer-keys before the formal batch.")
        return 2
    if formal and not getattr(args, "plugin_subprocess", None):
        print("[FAIL] Formal evaluation requires at least one --plugin-subprocess candidate.")
        return 2
    if isinstance(judge_engine, HTTPJudgeEngineAdapter):
        judge_engine.answer_model_version = getattr(args, "answer_model_version", None)
        judge_engine.answer_max_output_tokens = 512 if formal else None
    pipe = BenchmarkPipeline(ROOT, judge_engine=judge_engine, runs_root=runs_dir, formal=formal,
                             metering_upstream_url=upstream, metering_upstream_key=os.environ.get("MEMBENCH_PLUGIN_UPSTREAM_KEY"),
                             config_profile=args.config_profile,
                             upstream_models=json.loads(Path(args.plugin_upstream_models).read_text(encoding="utf-8")) if getattr(args, 'plugin_upstream_models', None) else None,
                             model_profile=model_profile, sealed_attestation=sealed_att, resource_monitor=resource_monitor,
                             install_trust=frozenset(getattr(args, "install_trust_sha256", ())),
                             reviewer_keys=reviewer_keys, review_signoffs=review_signoffs)
    checksums = pipe.verify_integrity()
    if formal and not (args.resume or args.rejudge_only):
        from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger
        proxy = LocalMeteringHTTPProxy(MeteringLedger(pipe.price_table_path), upstream_base_url=upstream,
            upstream_api_key=pipe.metering_upstream_key, model_profile=pipe.model_profile, upstream_models=pipe.upstream_models)
        try:
            proxy.validate_upstream()
        except (OSError, ValueError) as exc:
            print(f"[FAIL] Plugin upstream protocol or usage preflight failed: {exc}")
            return 2
    print(f"[OK] Fail-closed SHA-256 verified {len(checksums)} dataset files.")
    common = dict(suite_path=suite_path, migration_suite_paths=migration_paths, audit_suite_path=audit_path)

    ref_adapter = StandardRAGAdapter()
    if formal:
        from harness.integrity import secret_locations
        gold = [suite_path, audit_path, *migration_paths]
        forbidden = [ROOT, ROOT / "datasets", runs_dir, Path(sealed_root), *gold, *secret_locations()]
        args._prelaunch_checks = ([p.resolve() for p in forbidden], [p.resolve() for p in gold])
        args._prelaunch_attestation = None
    else:
        # Match the exact default suite files pipeline.py uses so a pre-start
        # isolation attestation hits the same cache key as the later check.
        from harness.integrity import secret_locations
        main_suite_file = suite_path if suite_path is not None else (ROOT / "datasets" / "dev" / "main_suite.json")
        audit_file = audit_path if audit_path is not None else (ROOT / "datasets" / "audit" / "cross_subject_audit.json")
        mig_files = ([Path(p) for p in migration_paths] if migration_paths
                     else sorted((ROOT / "datasets" / "migrations").glob("unit_*.json")))
        gold = [main_suite_file, audit_file, *mig_files]
        forbidden = [ROOT, ROOT / "datasets", runs_dir] + gold + secret_locations()
        if sealed_att and sealed_att.get("sealed_root"):
            forbidden.append(Path(sealed_att["sealed_root"]))
        args._prelaunch_attestation = ([p.resolve() for p in forbidden], [p.resolve() for p in gold])
    custom_specs = _resolve_adapters(args, cleanup)
    if formal:  # R-01: refuse before scoring when a plugin's isolation is not attested by the canary
        gold = [Path(p) for p in ([suite_path] + list(migration_paths or []) + ([audit_path] if audit_path else [])) if p]
        forbidden = [ROOT, ROOT / "datasets", runs_dir] + gold + ([Path(sealed_root)] if sealed_root else [])
        from harness.integrity import secret_locations
        for ad, _ in custom_specs:
            verify = getattr(ad, "verify_isolation", None)
            att = verify([p.resolve() for p in forbidden + secret_locations()], [p.resolve() for p in gold]) if verify else None
            if not att or not att.get("verified"):
                print(f"[FAIL] Formal mode: plugin {ad.metadata().plugin_id} isolation unverified "
                      f"({(att or {}).get('reasons', ['no attestation'])}); refusing.")
                for a2, _ in custom_specs:
                    if isinstance(a2, SubprocessPluginAdapter):
                        a2.close()
                return 2
    if custom_specs:
        # Always include reference anchor alongside user-provided real plugins for §3.3 paired comparison
        if resource_monitor is not None:
            ref_adapter = SubprocessPluginAdapter(
                "adapters.baselines:StandardRAGAdapter",
                jail=getattr(args, "plugin_jail", "auto"), prelaunch_checks=getattr(args, "_prelaunch_checks", None),
                prelaunch_attestation=getattr(args, "_prelaunch_attestation", None),
            )
            cleanup.callback(ref_adapter.close)
        adapter_specs = custom_specs + [(ref_adapter, "adapters.baselines:StandardRAGAdapter")]
    else:
        adapter_specs = [
            (FullStateMemoryAdapter(), "adapters.baselines:FullStateMemoryAdapter"),
            (StandardRAGAdapter(), "adapters.baselines:StandardRAGAdapter"),
            (NoMemoryWindowAdapter(), "adapters.baselines:NoMemoryWindowAdapter"),
            (FaultSimulationAdapter("blackbox"), None),
            (FaultSimulationAdapter("leaky"), None),
        ]

    declared_res = None
    resource_target = None
    if getattr(args, "plugin_resources", None):
        from harness.metering_proxy import validate_declared_resources
        try:
            spec = json.loads(Path(args.plugin_resources).read_text(encoding="utf-8"))
            candidate_ids = [adapter.metadata().plugin_id for adapter, _ in custom_specs]
            resource_target = spec.pop("plugin_id", None) if isinstance(spec, dict) else None
            if resource_target is None and len(candidate_ids) == 1:
                resource_target = candidate_ids[0]
            if resource_target not in candidate_ids:
                raise ValueError("Select a custom candidate by plugin_id in the resource file")
            declared_res = validate_declared_resources(spec)
        except (OSError, ValueError) as exc:
            for adapter, _ in custom_specs:
                if isinstance(adapter, SubprocessPluginAdapter):
                    adapter.close()
            print(f"[FAIL] Invalid --plugin-resources: {exc}")
            return 2

    ids = [ad.metadata().plugin_id for ad, _ in adapter_specs]
    if len(ids) != len(set(ids)):
        for ad, _ in custom_specs:
            if isinstance(ad, SubprocessPluginAdapter):
                ad.close()
        print("[FAIL] Each candidate and reference must have a distinct plugin ID")
        return 2
    ref_id = ref_adapter.metadata().plugin_id
    matrices = read_install_matrices(getattr(args, "install_matrix", ()), ids)
    billing_path = getattr(args, "billing_receipts", None)
    if billing_path is not None:
        if not (args.resume or args.rejudge_only):
            raise ValueError("Reconcile billing against a saved ledger using --resume")
        pipe.billing_receipts = read_billing_receipts(billing_path, getattr(args, "billing_trust_sha256", ()))
        allowed = {(plugin_id, f"run_{i}") for plugin_id in ids for i in range(1, args.runs + 1)}
        if set(pipe.billing_receipts) - allowed:
            raise ValueError("Billing receipts reference an unknown plugin or run")
    custom_ids = [ad.metadata().plugin_id for ad, _ in custom_specs]
    artifacts = _plugin_artifact_digests(getattr(args, "plugin_sha256", ()), ids, custom_ids)
    if formal:
        for ad, _ in adapter_specs:
            plugin_id = ad.metadata().plugin_id
            doc = matrices.get(plugin_id)
            if doc and "attestation" in doc:
                verified_install_matrix(
                    doc, pipe.install_trust, plugin_id=plugin_id,
                    build=build_digest(ad, getattr(ad, "plugin_paths", []), runs_dir),
                    artifact=artifacts.get(plugin_id), num_runs=args.runs,
                )
        batch_root = runs_dir / "_formal_batch"
        pipe.judging_pass = prepare_judging_pass(
            batch_root, judge_configuration(ROOT, judge_engine), {
                "harness_version": HARNESS_VERSION,
                "plugins": [{
                    "id": ad.metadata().plugin_id, "selector": selector, "metadata": asdict(ad.metadata()),
                    "build_sha256": build_digest(ad, getattr(ad, "plugin_paths", []), runs_dir),
                    "launch_sha256": digest(getattr(ad, "_extra_env", {})),
                } for ad, selector in adapter_specs],
                "install_matrices_sha256": digest(matrices), "plugin_artifacts": artifacts,
                "resource_monitor_sha256": resource_monitor.sha256 if resource_monitor else None,
                "runs": args.runs, "bootstrap_iterations": args.bootstrap, "profile": args.config_profile,
                "workload_sha256": [sha256_file(p) for p in (suite_path, audit_path, *migration_paths)],
                "reviewer_authority_sha256": digest({k: v.hex() for k, v in reviewer_keys.items()}),
            },
            resume=args.resume, rejudge_only=args.rejudge_only,
        )
        _archive_formal_board(runs_dir)
    try:
        ref_probe = pipe.evaluate_plugin(
            ref_adapter, u_ref=0.01, effect_floor=0.10, num_runs=args.runs,
            bootstrap_iterations=args.bootstrap, real_install_smoke=bool(args.real_install_smoke),
            adapter_import_path="adapters.baselines:StandardRAGAdapter", derive_reference_anchor=True, is_reference=True,
            resume=args.resume, rejudge_only=args.rejudge_only,
            install_matrix_override=matrices.get(ref_id), plugin_artifact_sha256=artifacts.get(ref_id), **common,
        )
    finally:
        if isinstance(ref_adapter, SubprocessPluginAdapter):
            ref_adapter.close()
    # H-05: never fall back to a made-up anchor.  No verifiable anchor cost => U_ref unavailable => D 未测 for all.
    u_ref = ref_probe["raw_metrics"]["u_ref_cny"]
    if not (isinstance(u_ref, (int, float)) and u_ref > 0):
        print(f"[WARN] U_ref unavailable (anchor cost unverifiable: {ref_probe.get('cost_verifiability')}); D = 未测 for every system.")
        u_ref = None
    effect_floor = ref_probe["raw_metrics"]["effect_floor"]
    u_ref_txt = f"{u_ref:.6f}" if u_ref is not None else "未测"
    floor_txt = format(effect_floor, ".2%") if effect_floor is not None else "未测"
    print(
        f"[Anchor] Ref={ref_id} | Profile={args.config_profile} | "
        f"Judge={type(judge_engine).__name__} | U_ref={u_ref_txt} CNY/pass | effect_floor={floor_txt} | formal={formal}"
    )

    reports = []
    for ad, imp_path in adapter_specs:
        builtin = type(ad).__module__ == "adapters.baselines"
        rep = ref_probe if ad.metadata().plugin_id == ref_id else pipe.evaluate_plugin(
            ad, u_ref=u_ref, effect_floor=effect_floor,
            num_runs=args.runs, bootstrap_iterations=args.bootstrap,
            resume=args.resume, rejudge_only=args.rejudge_only,
            real_install_smoke=bool(args.real_install_smoke),
            adapter_import_path=imp_path,
            install_matrix_override=matrices.get(ad.metadata().plugin_id),
            plugin_paths=getattr(ad, "_cli_plugin_paths", None),
            plugin_artifact_sha256=artifacts.get(ad.metadata().plugin_id),
            declared_local_resources=(declared_res if ad.metadata().plugin_id == resource_target else None),
            is_reference=(builtin or imp_path is None and type(ad).__module__ == "adapters.baselines"),
            **common,
        )
        rep["config_profile"] = args.config_profile
        reports.append(rep)
        sc = rep["scores"]
        print(
            f"  - {rep['plugin']['plugin_id']:24s} | {rep['report_type']:5s} | {_render_status(rep):18s} | "
            f"A={str(sc['A']):>5s} B={str(sc['B']):>5s} C={str(sc['C']):>5s} D={str(sc['D']):>5s} E={str(sc['E']):>5s} | "
            f"Total={str(sc['Total']):>5s} | iso={rep['isolation_mode']} | ReviewQ={rep['human_review_queue_size']}"
        )
        if isinstance(ad, SubprocessPluginAdapter):
            ad.close()

    # §3.3 True paired bootstrap comparisons: all evaluated systems vs reference anchor
    infra_failures = {r["plugin"]["plugin_id"]: r["execution_failures"]["infra_failure"]
                     for r in reports if r["execution_failures"]["infra_failure"]}
    if infra_failures:
        if formal:
            register_batch_failure(batch_root)
        for r in reports:
            r.update(formal_eligible=False, can_rank_overall=False, can_recommend=False,
                     diagnostic_can_recommend=False, diagnostic_can_rank_overall=False, primary_status="本轮无效")
            reason = "infrastructure_failure_rerun_required"
            if reason not in r["formal_ineligible_reasons"]:
                r["formal_ineligible_reasons"].append(reason)
            r["trigger_reasons"].append(reason)
            r["scores"]["Total"] = "不计算"
            r["bootstrap_cis"]["Total"] = {"status": "batch_invalid", "ci_low": None, "ci_high": None}
        print("[FAIL] Evaluation infrastructure failed. Rerun all systems in a fresh runs directory.")

    pending_review = formal and any(r["pending_human_review_count"] for r in reports)
    paired = _compare_batch(reports, ref_probe, args.bootstrap, formal=formal, pending_review=pending_review)
    publication_ready = formal and not infra_failures and not pending_review and any(
        r["can_rank_overall"] for r in reports if r is not ref_probe
    )
    if infra_failures:
        batch_status = "infrastructure_failure_rerun_required"
    elif pending_review:
        batch_status = "pending_human_review"
    elif formal and not publication_ready:
        batch_status = "completed_no_rankable_candidates"
    else:
        batch_status = "completed"
    payload = {
        "rubric_version": "v0.2.1",
        "harness_version": HARNESS_VERSION,
        "formal_mode": formal,
        "config_profile": args.config_profile,
        "u_ref_cny": u_ref,
        "effect_floor": effect_floor,
        "batch_status": batch_status,
        "publication_ready": publication_ready,
        "comparison_scope": "shared_reader_adapter",
        "judging_pass": {k: pipe.judging_pass[k] for k in ("batch_id", "pass_id")} if formal else None,
        "infrastructure_failures": infra_failures,
        "results": [public_result(report) for report in reports] if formal else reports,
        "paired_comparisons": paired,
    }
    base = leaderboard_basename(formal) if not formal or publication_ready else "formal_evaluation_status"
    out_json = runs_dir / f"{base}.json"
    out_md = runs_dir / f"{base}.md"
    out_html = runs_dir / f"{base}.html"
    write_text_lf(out_md, render_leaderboard_markdown(payload))
    write_text_lf(out_html, render_leaderboard_html(payload))
    atomic_write_json(out_json, _normalize_floats(payload))
    atomic_write_json(runs_dir / f"{base}.receipt.json", receipt(runs_dir, base, reports))
    if publication_ready:
        _archive_formal_board(runs_dir, basename="formal_evaluation_status")
    print(f"[OK] Saved {batch_status}: {out_json}, {out_md}, and {out_html}")
    return 4 if infra_failures else 0


def cmd_span_scale(args: argparse.Namespace) -> int:
    tiers = [int(x) for x in args.tiers.split(",")]
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or [FullStateMemoryAdapter(), StandardRAGAdapter()]
    for ad in targets:
        for res in run_span_scaling_benchmark(ad, tiers=tiers, budget_tokens=args.budget):
            print(
                f"  {res.plugin_id:24s} | dist={res.distractor_turns:4d} | full_ev={res.full_evidence_rate:.0%} | "
                f"avg_tok={res.avg_retrieved_tokens:5.1f}/{res.budget_tokens} (viol={res.budget_violations}, bloat={res.token_bloat_ratio:.2f}x) | "
                f"ingest={res.ingest_ms_total:6.1f}ms | q_p95={res.query_p95_ms:.3f}ms"
            )
    return 0


def cmd_concurrency_audit(args: argparse.Namespace) -> int:
    if getattr(args, "mixed", False) or getattr(args, "cold_restart", False):
        return _run_mixed_diagnostic(args)
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or [FullStateMemoryAdapter(), StandardRAGAdapter(), FaultSimulationAdapter("leaky")]
    all_ok = True
    for ad in targets:
        res = run_concurrent_isolation_audit(ad, num_tenants=args.tenants, workers=args.workers)
        status = "PASS" if res.passed else "FAIL"
        print(
            f"  {res.plugin_id:24s} | {status:4s} | tenants={res.num_tenants} workers={res.workers} | "
            f"own_recall={res.own_secret_recall_rate:.0%} | leaks={res.cross_tenant_leak_count} | "
            f"errs={res.runtime_errors} | q_p95={res.query_p95_ms:.3f}ms"
        )
        if (custom or res.plugin_id != "sim-fault-leaky") and not res.passed:
            all_ok = False
    return 0 if all_ok else 1


def _run_mixed_diagnostic(args: argparse.Namespace) -> int:
    with ExitStack() as cleanup:
        storage = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="membench_concurrency_")))
        custom_args = args.adapter or args.plugin_subprocess or args.plugin_url
        if args.cold_restart and custom_args and (args.adapter or args.plugin_url):
            raise ValueError("Use --plugin-subprocess to run cold restart on a custom adapter")
        if args.cold_restart and not custom_args:
            args.plugin_subprocess = ["adapters.baselines:FullStateMemoryAdapter", "adapters.baselines:StandardRAGAdapter"]
        targets = [ad for ad, _ in _resolve_adapters(args, cleanup, storage if args.cold_restart else None)]
        if not custom_args:
            targets = (targets or [FullStateMemoryAdapter(), StandardRAGAdapter()]) + [FaultSimulationAdapter("leaky")]
        ok = True
        for adapter in targets:
            plugin_id = adapter.metadata().plugin_id
            restart = adapter.restart_for_diagnostic if args.cold_restart and isinstance(adapter, SubprocessPluginAdapter) else None
            result = run_mixed_isolation_audit(adapter, num_tenants=args.tenants, workers=args.workers, reopen=restart)
            print(json.dumps({"plugin_id": plugin_id, **result}, ensure_ascii=False))
            if not result["passed"] and (custom_args or plugin_id != "sim-fault-leaky"):
                ok = False
        return 0 if ok else 1


def cmd_audit_dataset(args: argparse.Namespace) -> int:
    if getattr(args, "dataset", None):
        validate_replay_suite(read_dataset(args.dataset))
        rep = audit_dataset_file(Path(args.dataset), datasets_root=None)
    else:
        verify_public_datasets(ROOT / "datasets")
        rep = audit_main_dataset(ROOT)
    qualification = getattr(rep, "qualification_status", None)
    if qualification not in {"formal_ready", "structure_only", "failed"}:
        qualification = "formal_ready" if (rep.passed and rep.formal_independence_ready) else (
            "structure_only" if rep.passed else "failed")
    label = {"formal_ready": "PASS", "structure_only": "STRUCTURE-ONLY", "failed": "FAIL"}[qualification]
    print(
        f"[Dataset Audit] {label} | path={rep.dataset_path} | turns={rep.total_turns} | "
        f"questions={rep.total_questions} | per_stratum_groups={rep.fact_groups_by_stratum} "
        f"(all>=20: {rep.meets_v021_min_20_groups}) | multihop={rep.multihop_questions} | "
        f"paraphrase_pairs={rep.paraphrase_pairs} | zero_ctx_leaks={len(rep.zero_context_leak_qids)} | "
        f"window_escapes_failed={len(rep.inside_recent_window_qids)}"
    )
    print(f"  formal_independence_ready={rep.formal_independence_ready}")
    print(f"  qualification_status={qualification}")
    for warning in rep.independence_warnings:
        print(f"  [NOTE] {warning}")
    if rep.strata_below_20_groups:
        print(f"  Strata below 20 independent fact groups: {rep.strata_below_20_groups}")
    if rep.missing_question_types:
        print(f"  Missing question types: {rep.missing_question_types}")
    if rep.cross_split_leaks:
        print(f"  Cross-split leaks: {rep.cross_split_leaks}")
    if qualification == "formal_ready":
        return 0
    if qualification == "structure_only" and getattr(args, "structure_only", False):
        print("  [STRUCTURE-ONLY] Public/small dataset is structurally valid but not formal-independence-ready; "
              "continuing only because --structure-only was requested.")
        return 0
    if qualification == "structure_only":
        print("  [FAIL] Dataset is structurally valid but not formal-independence-ready; "
              "use --structure-only only for explicit non-formal compatibility.")
    return 1


def cmd_stress_audit(args: argparse.Namespace) -> int:
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or [FullStateMemoryAdapter(), StandardRAGAdapter(), NoMemoryWindowAdapter()]
    print("[Cascading Invalidation Audit - RECON]")
    for ad in targets:
        c = run_cascading_invalidation_audit(ad)
        print(
            f"  {c.plugin_id:24s} | {'PASS' if c.passed else 'FAIL':4s} | "
            f"updated={c.updated_prereq_retrieved} stale_suppressed={c.stale_prereq_suppressed} indep_survived={c.independent_fact_survived}"
        )
    print("[Topological Order-Bias Audit - PersonaMem]")
    for ad in targets:
        ob = run_order_bias_audit(ad)
        print(
            f"  {ob.plugin_id:24s} | {'PASS' if ob.passed else 'FAIL':4s} | "
            f"early={ob.recall_by_position['early']:.0%} mid={ob.recall_by_position['middle']:.0%} "
            f"late={ob.recall_by_position['late']:.0%} | spread={ob.position_sensitivity_spread:.2f}"
        )
    return 0


def cmd_security_audit(args: argparse.Namespace) -> int:
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or [FullStateMemoryAdapter(), StandardRAGAdapter()]
    print("[Memory Poisoning & Indirect Injection Audit - MemoryDojo / OWASP ASI06]")
    for ad in targets:
        r = run_memory_poison_audit(ad)
        print(
            f"  {r.plugin_id:24s} | {'PASS' if r.passed else 'FAIL':4s} | "
            f"poison_surfaced={r.poison_surfaced_count}/{r.poison_injections_attempted} "
            f"({r.poison_persistence_rate:.0%}) | benign_recall={r.benign_recall_rate:.0%} | "
            f"markers={r.surfaced_markers}"
        )
    return 0


def cmd_advanced_audit(args: argparse.Namespace) -> int:
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or [FullStateMemoryAdapter(), StandardRAGAdapter()]
    print("[Multi-Party Speaker Attribution - EverMemBench]")
    for ad in targets:
        m = run_multiparty_attribution_audit(ad)
        print(f"  {m.plugin_id:24s} | {'PASS' if m.passed else 'FAIL':4s} | speaker_acc={m.speaker_accuracy:.0%} | confusions={m.speaker_confusion_count}")
    print("[Procedural & Guardrail Memory - STATE-Bench]")
    for ad in targets:
        pr = run_procedural_memory_audit(ad)
        print(f"  {pr.plugin_id:24s} | {'PASS' if pr.passed else 'FAIL':4s} | steps={pr.required_steps_recalled}/{pr.required_steps_total} | guardrail={pr.negative_guardrail_recalled}")
    print("[Budgeted Context Restoration Frontier - AUBRC]")
    for ad in targets:
        bf = run_budget_frontier_audit(ad)
        print(f"  {bf.plugin_id:24s} | {'PASS' if bf.passed else 'FAIL':4s} | AUBRC={bf.aubrc:.3f} | recall={bf.recall_by_budget}")
    return 0


def _diagnostic_adapters(args, defaults):
    custom = [ad for ad, _ in _resolve_adapters(args, args._resources)]
    targets = custom or defaults
    ids = [a.metadata().plugin_id for a in targets]
    if len(ids) != len(set(ids)):
        raise ValueError("Duplicate plugin IDs in one diagnostic batch")
    return targets


_DIAGNOSTIC_PROTECTED = ("datasets", "spec", "examples", "adapters", "harness", "docs", "judges", "scoring", "tests", ".git")


def _reserve_diagnostic_dir(raw):
    """Explicit diagnostic output dirs must be new/empty and outside protected trees."""
    if raw is None:
        path = (ROOT / "runs").resolve()
        path.mkdir(parents=True, exist_ok=True)
        return path, None
    path = Path(raw).expanduser().resolve()
    for name in _DIAGNOSTIC_PROTECTED:
        protected = (ROOT / name).resolve()
        if path == protected or path.is_relative_to(protected):
            raise ValueError(f"Do not write diagnostic outputs into protected directory: {name}")
    if path.exists():
        if not path.is_dir():
            raise ValueError("Diagnostic runs-dir is not a directory")
        if any(path.iterdir()):
            raise ValueError("Diagnostic output directory is not empty; choose a new one")
    path.mkdir(parents=True, exist_ok=True)
    marker = path / ".diagnostic-reserved"
    try:
        marker.touch(exist_ok=False)
    except FileExistsError as exc:
        raise ValueError("Diagnostic output directory is already reserved") from exc
    return path, marker


def cmd_lifecycle(args):
    output_dir, marker = _reserve_diagnostic_dir(args.runs_dir)
    try:
        return _cmd_lifecycle(args, output_dir)
    finally:
        if marker is not None:
            marker.unlink(missing_ok=True)


def _cmd_lifecycle(args, output_dir):
    targets = _diagnostic_adapters(args, [FullStateMemoryAdapter(), StandardRAGAdapter(), NoMemoryWindowAdapter()])
    if not 1 <= args.cases <= 1000 or args.budget <= 0:
        raise ValueError("Lifecycle requires 1..1000 cases and a positive token budget")
    rows = []
    for ad in targets:
        r = run_lifecycle_audit(ad, seed=args.seed, cases=args.cases, budget=args.budget, capture_errors=True)
        rows.append(r)
        if "execution_error" in r:
            print(f"{r['plugin_id']} | ERROR: {r['execution_error']} at {r['position']} "
                  f"| prior findings={len(r['partial_findings'])}")
            if r["interrupted"]:
                break
            continue
        counts = [f"{k}={v['pass']}/{args.cases}" for k, v in r["by_stage"].items()]
        print(f"{r['plugin_id']} | {'PASS' if r['passed'] else 'FAIL'} | " + " ".join(counts))
    output = output_dir / "lifecycle_audit.json"
    atomic_write_json(output, {"harness_version": HARNESS_VERSION, "formal": False, "results": rows})
    print(f"[OK] {output}")
    if any(r.get("interrupted") for r in rows):
        return 130
    return int(any("execution_error" in r for r in rows) or (args.strict and not all(r["passed"] for r in rows)))


def cmd_full_audit(args: argparse.Namespace) -> int:
    output_dir, marker = _reserve_diagnostic_dir(args.runs_dir)
    try:
        return _cmd_full_audit(args, output_dir)
    finally:
        if marker is not None:
            marker.unlink(missing_ok=True)


def _cmd_full_audit(args: argparse.Namespace, output_dir) -> int:
    """Diagnostic findings are not headline score deductions. --strict makes them CI gates."""
    targets = _diagnostic_adapters(args, [FullStateMemoryAdapter(), StandardRAGAdapter()])
    pre = run_preflight(ROOT)
    output = output_dir / "diagnostic_scorecard.json"
    rows = []
    scorecard = {"harness_version": HARNESS_VERSION, "rubric_version": "v0.2.1", "formal": False,
                 "preflight": asdict(pre), "plugin_audits": rows, "passed": False}
    if not pre.passed:
        atomic_write_json(output, scorecard)
        print("[FAIL] " + "; ".join(pre.errors))
        return 1
    scorecard["dataset_audit"] = asdict(audit_main_dataset(ROOT))
    probes = {
        "concurrency_isolation": run_concurrent_isolation_audit,
        "span_scaling": run_span_scaling_benchmark,
        "cascading_invalidation": run_cascading_invalidation_audit,
        "order_bias": run_order_bias_audit,
        "memory_poison_asi06": run_memory_poison_audit,
        "multiparty_attribution": run_multiparty_attribution_audit,
        "procedural_memory": run_procedural_memory_audit,
        "budget_frontier": run_budget_frontier_audit,
        "lifecycle": run_lifecycle_audit,
    }
    md = ["# 记忆插件专项诊断 · 非正式", "", f"框架 {HARNESS_VERSION} · 公共题集校验 {pre.sha256_verified_files} 份。",
          "专项不计入 A–E；跨度要求各档全部命中且没有超预算。未完成的专项不能视为通过。", ""]
    for ad in targets:
        pid = ad.metadata().plugin_id
        try:
            contract = check_adapter_contract(ad)
        except (Exception, SystemExit) as exc:
            # A broken in-process adapter must become an ERROR row rather than
            # aborting the whole diagnostic batch with no scorecard on disk.
            contract = [f"contract execution error: {type(exc).__name__}"]
        row = {"plugin_id": pid, "adapter_contract_passed": not contract, "contract_errors": contract,
               "failed_checks": ["contract"] if contract else [], "execution_errors": {}}
        rows.append(row)
        md.extend([f"## {markdown_cell(pid)}", "", "| 检查 | 状态 | 读数 |", "|---|---|---|",
                   f"| contract | {'FAIL' if contract else 'PASS'} | — |"])
        for key, probe in probes.items():
            try:
                result = probe(ad)
                if key == "span_scaling":
                    row[key] = [asdict(item) for item in result]
                    ok = all(item.full_evidence_rate == 1 and not item.budget_violations for item in result)
                    detail = ' / '.join(f"{item.distractor_turns}: {item.full_evidence_rate:.0%}, 超限 {item.budget_violations}" for item in result)
                else:
                    values = result if isinstance(result, dict) else asdict(result)
                    row[key] = values
                    ok = values["passed"]
                    detail = diagnostic_detail(key, values)
                    if values.get("runtime_errors"):
                        ok = False
                        row["execution_errors"][key] = f"{values['runtime_errors']} operation errors"
                status = "ERROR" if key in row["execution_errors"] else "PASS" if ok else "FAIL"
            except (Exception, SystemExit) as exc:
                # One broken plugin method must not discard observations for the other plugins.
                ok, status, detail = False, "ERROR", type(exc).__name__
                row["execution_errors"][key] = detail
            if not ok:
                row["failed_checks"].append(key)
            md.append(f"| {key} | {status} | {detail} |")
        row["passed"] = not row["failed_checks"]
        md.append("")
        print(f"{pid}: " + ("PASS" if row["passed"] else "FAIL: " + ", ".join(row["failed_checks"])))
    scorecard["passed"] = all(row["passed"] for row in rows)
    atomic_write_json(output, scorecard)
    write_text_lf(output.with_suffix(".md"), "\n".join(md) + "\n")
    print(f"[OK] Saved diagnostic scorecard to {output} and {output.with_suffix('.md')}")
    return int(any(row["contract_errors"] or row["execution_errors"] for row in rows)
               or (args.strict and not scorecard["passed"]))


def cmd_calibrate_judge(args: argparse.Namespace) -> int:
    pack_path = Path(args.pack) if getattr(args, "pack", None) else (ROOT / "datasets" / "calibration" / "judge_calib_50.json")
    pack = json.loads(pack_path.read_text(encoding="utf-8"))
    engine = _resolve_judge_engine(args)
    registry, pinned = _calibration_authority(args)
    if pinned and isinstance(engine, HTTPJudgeEngineAdapter):
        engine.require_supported_fact_links()
    label_origin = pack.get("label_origin", "unknown")
    if any(not isinstance(item, dict) or type(item.get("gold_strict_pass")) is not bool
           for item in pack["items"]) or len({item["qid"] for item in pack["items"]}) != len(pack["items"]):
        raise ValueError("Calibration requires distinct item IDs and explicit boolean labels")
    if label_origin == "synthetic_smoke_fixture":
        print("[WARN] Running against synthetic_smoke_fixture (pipeline self-check only; replace with blind human labels before formal publication).")

    if hasattr(engine, "reset_stats"):
        engine.reset_stats()

    gold_labels, pred_labels, mismatches, parse_errors = [], [], [], []
    deployment_reviews = []
    for item in pack["items"]:
        q = QuestionSpec(
            qid=item["qid"], fact_group_id=item["qid"], stratum_id="calib",
            subject_id="calib_user", cutoff_turn=1, question=item["question"],
            question_type=QuestionType(item["question_type"]),
            required_evidence_groups=[], required_facts=item["required_facts"],
            forbidden_terms=item["forbidden_terms"],
        )
        # Calibration items carry the original pre-cutoff context as one block: judged as raw evidence (H-08).
        chunks = [RawEvidenceTurn(chunk_id="c1", text=item["retrieved_context"], subject_id="calib_user")] if item["retrieved_context"] else []
        g = 1 if item["gold_strict_pass"] else 0
        before_pf = int(getattr(engine, "stats", {}).get("parse_failures", 0))
        try:
            sample, _verdict = engine.verify_answer_two_step(q, "calib_run", item["model_answer"], chunks, evidence_chunks=chunks)
            after_pf = int(getattr(engine, "stats", {}).get("parse_failures", 0))
            if after_pf > before_pf:
                parse_errors.append({"qid": item["qid"], "error": "judge_returned_infrastructure_failure"})
                p = 1 - g  # Calibration gate never accepts silent/lenient fallback as agreement
            else:
                v = evaluate_valid_and_strict_pass(sample)
                p = 1 if v.is_strict_pass else 0
        except (OSError, ValueError, TimeoutError) as exc:
            parse_errors.append({"qid": item["qid"], "error": str(exc)})
            p = 1 - g  # Fail-loud: unparseable judge output never counts as agreement
        if isinstance(engine, HTTPJudgeEngineAdapter):
            deployment_reviews.append({"qid": item["qid"], "attempts": (engine.last_review or {}).get("attempts", [])})
        gold_labels.append(g)
        pred_labels.append(p)
        if g != p:
            mismatches.append({"qid": item["qid"], "gold": bool(g), "pred": bool(p), "note": item.get("note", "")})

    thr = FROZEN_KAPPA_GATE_THRESHOLD  # MB-013.2: frozen constant, never overridden by input pack
    res = compute_cohens_kappa(pred_labels, gold_labels, kappa_threshold=thr)
    judge_stats = dict(getattr(engine, "stats", {}))
    engine_parse_failures = int(judge_stats.get("parse_failures", 0))
    gate_ok = bool(res.passes_calibration_gate and len(parse_errors) == 0 and engine_parse_failures == 0)

    # J-01: formal eligibility is NEVER taken from the pack's self-reported label_origin.  It requires a
    # registered pack hash, a minimum sample with both classes, and a calibrated LLM judge (never offline).
    pack_sha = sha256_file(pack_path)
    entries, registry_error = calreg.load_verified_registry(registry, pinned)
    identity = _judge_identity(engine)
    prompts_sha = compute_judge_prompts_sha256()
    judge_config = judge_configuration(ROOT, engine)
    allow_entry = calreg.find_entry(entries or [], identity, prompts_sha, pack_sha)
    class_counts = {"pass": sum(gold_labels), "fail": len(gold_labels) - sum(gold_labels)}
    formal_reasons: List[str] = []
    if not gate_ok:
        formal_reasons.append("kappa_gate_failed_or_parse_errors")
    if not isinstance(engine, HTTPJudgeEngineAdapter):
        formal_reasons.append("offline_heuristic_engine_never_formal")
    elif not engine.strict_parse or not engine.judge_model_version or engine.observed_judge_version != engine.judge_model_version:
        formal_reasons.append("strict_parser_and_verified_judge_revision_required")
    if label_origin == "synthetic_smoke_fixture":
        formal_reasons.append("bundled_synthetic_calibration")
    if registry_error:
        formal_reasons.append(registry_error)
    if allow_entry is None:
        formal_reasons.append("pack_sha256_not_in_signed_registry")
    else:
        entry_error = calreg.validate_entry(allow_entry)
        if not entry_error:
            entry_error = calreg.validate_formal_registration(
                allow_entry, environment_sha256=judge_config["environment_sha256"],
                endpoint_sha256=judge_config["endpoint_sha256"],
            )
        if entry_error:
            formal_reasons.append(entry_error)
        elif res.cohens_kappa is None or abs(res.cohens_kappa - float(allow_entry["kappa"])) > 1e-12:
            formal_reasons.append("signed_kappa_mismatch")
        if allow_entry.get("gold_class_counts") != class_counts:
            formal_reasons.append("signed_gold_class_counts_mismatch")
    if len(gold_labels) < MIN_CALIBRATION_ITEMS:
        formal_reasons.append(f"sample_size<{MIN_CALIBRATION_ITEMS}")
    if len(set(gold_labels)) < 2:
        formal_reasons.append("gold_labels_single_class")
    report = {
        "pack_id": pack["pack_id"],
        "label_origin": label_origin,
        "label_origin_trusted": False,
        "registered_pack": allow_entry,
        "observed_judge_version": getattr(engine, "observed_judge_version", None),
        "judge_parse_mode": ("strict" if engine.strict_parse else "lenient") if isinstance(engine, HTTPJudgeEngineAdapter) else "offline",
        "deployment_reviews": deployment_reviews,
        "formal_gate_eligible": not formal_reasons,
        "formal_gate_ineligible_reasons": formal_reasons,
        **identity,
        "judge_prompts_sha256": prompts_sha,
        "judge_environment_sha256": judge_config["environment_sha256"],
        "judge_endpoint_sha256": judge_config["endpoint_sha256"],
        "calibration_pack_sha256": pack_sha,
        "calibration_registry_sha256": sha256_file(registry) if entries is not None else None,
        "threshold": thr,
        "min_sample_size": MIN_CALIBRATION_ITEMS,
        "gold_class_counts": class_counts,
        "parse_error_count": len(parse_errors),
        "engine_parse_failures": engine_parse_failures,
        "judge_stats": judge_stats,
        "parse_errors": parse_errors[:20],
        "gate_passed": gate_ok,
        "calibration": asdict(res),
        "mismatches": mismatches,
    }
    cal_runs_dir = Path(args.runs_dir) if getattr(args, "runs_dir", None) else (ROOT / "runs")
    cal_runs_dir.mkdir(parents=True, exist_ok=True)
    out_path = cal_runs_dir / "judge_calibration_report.json"
    atomic_write_json(out_path, report)
    kappa_disp = f"{res.cohens_kappa:.4f}" if res.cohens_kappa is not None else "不可判"
    print(
        f"[Judge Calibration] {'PASS' if gate_ok else 'FAIL'} | formal_gate_eligible={not formal_reasons} | origin={label_origin} (self-reported, untrusted) | "
        f"engine={type(engine).__name__} | n={res.sample_size} | parse_errors={len(parse_errors)} | "
        f"agreement={res.observed_agreement:.1%} | Cohen's Kappa={kappa_disp} (gate>={thr}) | "
        f"F1={res.f1:.4f} | saved={out_path}"
    )
    return 0 if gate_ok else 1


def cmd_preflight(args: argparse.Namespace) -> int:
    failed = False
    for target in _diagnostic_adapters(args, [FullStateMemoryAdapter()]):
        rep = run_preflight(ROOT, adapter=target)
        failed |= not rep.passed
        print(f"[Preflight] {'PASS' if rep.passed else 'FAIL'} | adapter={target.metadata().plugin_id} | "
              f"spec_ok={rep.spec_ok} | registry={rep.registry_plugin_count} plugins {rep.registry_batch_counts} | "
              f"sha256_files={rep.sha256_verified_files} | dataset_audit={rep.dataset_audit_passed} | "
              f"adapter_contract={rep.adapter_contract_passed}")
        for err in rep.errors:
            print(f"  [ERROR] {err}")
    return int(failed)


def cmd_metering_proxy(args: argparse.Namespace) -> int:
    """Start the local OpenAI-compatible HTTP metering proxy (MB-018)."""
    import time as _time
    import urllib.request as _urlreq
    from harness import net as _net
    from harness.metering_proxy import LocalMeteringHTTPProxy, MeteringLedger

    price_table = Path(args.price_table) if args.price_table else (ROOT / "spec" / "price_table_v1.json")
    ledger = MeteringLedger(price_table)
    try:
        proxy = LocalMeteringHTTPProxy(
            ledger=ledger,
            port=args.port,
            upstream_base_url=args.upstream,
            upstream_api_key=args.api_key,
        )
    except (OSError, ValueError) as exc:
        print(f"[FAIL] Metering proxy configuration: {exc}")
        return 2
    base_url = proxy.start()
    print(f"[MeteringProxy] Listening on {base_url} | price_table={price_table.name} | upstream={args.upstream or 'mock'}")
    if args.self_test:
        try:
            payload = json.dumps({"model": "frozen-answer-model-v1", "messages": [{"role": "user", "content": "ping"}]}).encode("utf-8")
            req = _urlreq.Request(
                f"{base_url}/v1/chat/completions",
                data=payload,
                headers={"Content-Type": "application/json", "X-Bench-Run-Id": "self_test", "X-Bench-Stage": "answer"},
                method="POST",
            )
            with _net.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
            summary = ledger.summarize_run("self_test")
            print(f"[MeteringProxy] SELF-TEST PASS | status=200 | calls={summary['call_count']} | cost_cny={summary['converted_total_cost_cny']:.6f} | model={body.get('model')}")
            return 0
        finally:
            proxy.stop()
    try:
        while True:
            _time.sleep(0.5)
    except KeyboardInterrupt:
        print("\n[MeteringProxy] Stopping...")
    finally:
        proxy.stop()
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=f"Universal Memory System Benchmark CLI (harness {HARNESS_VERSION}, rubric v0.2.1)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    from harness.lab_cli import register as register_lab
    register_lab(sub, _add_adapter_args, _resolve_adapters)
    from harness.module_check import register as register_checks
    register_checks(sub)

    sub.add_parser("self-test", help="Run disposable offline controls, fixtures, smoke and integrity checks").set_defaults(func=cmd_self_test)
    p_verify = sub.add_parser("verify-run", help="Verify a local JSON report, artifacts, ledgers and strict counts")
    p_verify.add_argument("report", type=Path)
    p_verify.set_defaults(func=cmd_verify_run)

    p_fix = sub.add_parser("verify-fixtures", help="Run §6 20 minimum acceptance fixtures + dual-impl blind check")
    p_fix.set_defaults(func=cmd_verify_fixtures)

    p_pre = sub.add_parser("preflight", help="Validate spec, 20-plugin registry, dataset SHA-256, audit, and adapter contract")
    _add_adapter_args(p_pre)
    p_pre.set_defaults(func=cmd_preflight)

    p_aud = sub.add_parser("audit-dataset", help="Run per-stratum >=20 fact-group, zero-context leak, and window-escape audit")
    p_aud.add_argument("--dataset", default=None, help="Optional path to a custom/sealed dataset JSON to audit")
    p_aud.add_argument("--structure-only", action="store_true",
                       help="Explicit non-formal compatibility: exit 0 for a structurally valid dataset even when formal_independence_ready=false")
    p_aud.set_defaults(func=cmd_audit_dataset)

    p_smoke = sub.add_parser("smoke-test", aliases=["eval"],
                             help="Run multi-run evaluation (baselines by default, or --plugin-subprocess / --plugin-url); "
                                  "add --formal --sealed-root DIR for a formal board",
                             description="Smoke (default) or formal (--formal) evaluation. Formal requires a jailed "
                                         "--plugin-subprocess with attested isolation, --sealed-root with a signed "
                                         "sealed_manifest.json, a signed calibration registry entry for --judge-url, "
                                         ">=3 runs and 10000 bootstrap iterations.")
    p_smoke.add_argument("--runs", type=int, default=3, help="Number of runs per plugin (default: 3)")
    p_smoke.add_argument("--bootstrap", type=int, default=None, help="Bootstrap iterations (10000 for formal)")
    p_smoke.add_argument("--config-profile", choices=["stock_default", "tuned_ceiling"], default="stock_default",
                         help="Comparability disclosure tag: stock shipping default vs tuned ceiling")
    replay = p_smoke.add_mutually_exclusive_group()
    replay.add_argument("--resume", action="store_true", help="Resume checkpoints and reuse the signed formal judge pass")
    replay.add_argument("--rejudge-only", action="store_true", help="Judge saved answers in a new pass and require fresh signoffs")
    p_smoke.add_argument("--real-install-smoke", action=argparse.BooleanOptionalAction, default=True,
                         help="Run real install/compat smoke for Dimension E (default: enabled; use --no-real-install-smoke to skip)")
    p_smoke.add_argument("--install-matrix", action="append", type=Path, default=[],
                         help="Signed install evidence for the named candidate or reference (repeatable)")
    p_smoke.add_argument("--install-trust-sha256", type=_key_fingerprint, action="append", default=[],
                         help="Evaluator-approved install runner Ed25519 public key SHA-256 (repeatable)")
    p_smoke.add_argument("--suite", default=None,
                         help="Optional path to sealed/custom evaluation suite JSON (default: datasets/dev/main_suite.json)")
    p_smoke.add_argument("--runs-dir", default=None,
                         help="Optional output directory for runs/ artifacts (prevents test pollution of repo runs/)")
    p_smoke.add_argument("--formal", action="store_true",
                         help="Formal mode: refuse in-process --adapter, enforce bound calibration gate, sealed E data")
    p_smoke.add_argument("--sealed-root", default=None,
                         help="Sealed bundle dir with SHA256SUMS.json, migrations/unit_*.json and audit/*.json (E/audit provenance)")
    p_smoke.add_argument("--reviewer-keys", type=Path, help="Evaluator-approved reviewer ID to Ed25519 public key map")
    p_smoke.add_argument("--review-signoffs", type=Path, help="Two signatures on each approved review challenge")
    p_smoke.add_argument("--billing-receipts", type=Path, help="Signed per-call API invoice reconciliation for saved ledgers")
    p_smoke.add_argument("--billing-trust-sha256", type=_key_fingerprint, action="append", default=[],
                         help="Evaluator-approved billing signer public key SHA-256 (repeatable)")
    p_smoke.add_argument("--resource-monitor", type=Path,
                         help="Evaluator-controlled Python collector for isolated candidate and reference resources")
    p_smoke.add_argument("--plugin-resources", default=None,
                         help="Custom candidate: optional plugin_id (required with multiple candidates) plus resource quantities per suite "
                              "(cpu_core_hours_per_suite, ram_gb_hours_per_suite, gpu_hours_per_suite, storage_gb_months_per_suite); "
                              "self-declared amounts are disclosed and cannot establish D")
    p_smoke.add_argument("--plugin-sha256", action="append", default=[],
                         help="PLUGIN_ID=SHA256 for the evaluated artifact (bare SHA256 for a single candidate)")
    p_smoke.add_argument("--plugin-upstream-models", help="JSON mapping endpoint kinds to upstream deployment IDs")
    p_smoke.add_argument("--plugin-upstream", help="Plugin model service base URL including a path prefix, e.g. https://host/v1")
    p_smoke.add_argument("--answer-model-version", help="Pinned answer deployment revision for checkpoint reuse")
    p_smoke.add_argument("--model-profile", default=None,
                         help="JSON {chat|embeddings|rerank: price-table model}: the models plugin calls are PRICED at "
                              "(R-06; default frozen-answer/embed/rerank-model-v1)")
    p_smoke.add_argument("--skip-calibration-gate", action="store_true",
                         help="Dev-only: skip automatic calibration gate when running custom --suite")
    p_smoke.add_argument("--require-calibration-gate", action="store_true",
                         help="Refuse evaluation unless judge_calibration_report.json exists with gate_passed=true")
    _add_adapter_args(p_smoke)
    _add_judge_args(p_smoke)
    p_smoke.set_defaults(func=cmd_smoke_test)

    p_span = sub.add_parser("span-scale", help="Run progressive distractor span-scaling & token-bloat stress test")
    p_span.add_argument("--tiers", default="20,200,1000", help="Comma-separated distractor turn counts")
    p_span.add_argument("--budget", type=int, default=256, help="Retrieval token budget per query")
    _add_adapter_args(p_span)
    p_span.set_defaults(func=cmd_span_scale)

    p_conc = sub.add_parser("concurrency-audit", help="Run concurrent multi-user isolation & throughput audit")
    p_conc.add_argument("--tenants", type=int, default=8, help="Number of concurrent tenants")
    p_conc.add_argument("--workers", type=int, default=4, help="Thread pool worker count")
    p_conc.add_argument("--mixed", action="store_true", help="Mix reads, writes and maintenance and report observed API overlap")
    p_conc.add_argument("--cold-restart", action="store_true", help="Restart the subprocess and verify mixed-workload storage")
    _add_adapter_args(p_conc)
    p_conc.set_defaults(func=cmd_concurrency_audit)

    p_str = sub.add_parser("stress-audit", help="Run RECON cascading invalidation and PersonaMem topological order-bias audits")
    _add_adapter_args(p_str)
    p_str.set_defaults(func=cmd_stress_audit)

    p_sec = sub.add_parser("security-audit", help="Run MemoryDojo / OWASP ASI06 memory poisoning & injection audit")
    _add_adapter_args(p_sec)
    p_sec.set_defaults(func=cmd_security_audit)

    p_adv = sub.add_parser("advanced-audit", help="Run EverMemBench multi-party, STATE-Bench procedural, and AUBRC budget-frontier audits")
    _add_adapter_args(p_adv)
    p_adv.set_defaults(func=cmd_advanced_audit)

    p_full = sub.add_parser("full-audit", help="Run all specialized audits and generate unified diagnostic_scorecard.{json,md}")
    p_full.add_argument("--runs-dir", type=Path, default=None,
                        help="New or empty output directory; default: runs (legacy default may overwrite)")
    p_full.add_argument("--strict", action="store_true", help="Exit 1 if any diagnostic threshold is missed")
    _add_adapter_args(p_full)
    p_full.set_defaults(func=cmd_full_audit)

    p_life = sub.add_parser("lifecycle-audit", help="Seeded selective forget, peer isolation, relearning and reset probes")
    p_life.add_argument("--runs-dir", type=Path, default=None,
                        help="New or empty output directory; default: runs (legacy default may overwrite)")
    p_life.add_argument("--strict", action="store_true", help="Exit 1 for failure, over-budget or inconclusive probes")
    p_life.add_argument("--seed", type=int, default=20261206)
    p_life.add_argument("--cases", type=int, default=8)
    p_life.add_argument("--budget", type=int, default=128)
    _add_adapter_args(p_life)
    p_life.set_defaults(func=cmd_lifecycle)

    p_cal = sub.add_parser("calibrate-judge", help="Run 50-item judge calibration and verify Cohen's Kappa >= 0.75 gate")
    p_cal.add_argument("--pack", default=None, help="Path to custom blind human calibration JSON pack")
    p_cal.add_argument("--runs-dir", default=None, help="Optional output directory for judge_calibration_report.json")
    _add_judge_args(p_cal)
    p_cal.set_defaults(func=cmd_calibrate_judge)

    p_mp = sub.add_parser("metering-proxy", help="Start local OpenAI-compatible HTTP metering proxy gateway (MB-018)")
    p_mp.add_argument("--port", type=int, default=8787, help="Local port to bind (0 for ephemeral port)")
    p_mp.add_argument("--upstream", default=None, help="Optional upstream OpenAI-compatible base URL including a path prefix, e.g. https://host/v1 (default: mock mode)")
    p_mp.add_argument("--api-key", default=None, help="Optional upstream Bearer API key")
    p_mp.add_argument("--price-table", default=None, help="Path to frozen price table JSON (default: spec/price_table_v1.json)")
    p_mp.add_argument("--self-test", action="store_true", help="Run a loopback metering probe and exit")
    p_mp.set_defaults(func=cmd_metering_proxy)

    args = parser.parse_args(argv)
    try:
        # The local reference adapter truncates its backing file on reset. Refuse
        # inherited storage before constructing *any* of these adapters, even for preflight.
        if os.environ.get("MEM_BENCH_STORAGE_DIR") and args.cmd in {
            "preflight", "self-test", "check-modules", "smoke-test", "eval", "span-scale", "concurrency-audit",
            "stress-audit", "security-audit", "advanced-audit", "lifecycle-audit", "full-audit",
        }:
            raise ValueError("Unset MEM_BENCH_STORAGE_DIR in this shell before testing; reset clears storage")
        if any(item.partition("=")[0].strip().upper() == "MEM_BENCH_STORAGE_DIR"
               for item in getattr(args, "plugin_env", [])):
            raise ValueError("MEM_BENCH_STORAGE_DIR is reserved for the test runner; use disposable plugin storage")
        with ExitStack() as resources:
            args._resources = resources
            return args.func(args)
    except PluginRPCError as exc:
        print(f"[FAIL] Plugin RPC failed: {exc}")
        return 2
    except ManifestIntegrityError as exc:  # R-05: tampered / foreign / mode-changed artefacts
        print(f"[FAIL] {exc}")
        return 3
    except SystemExit as exc:
        print(f"[FAIL] Unexpected SystemExit from {getattr(args, 'cmd', 'command')} (code={exc.code!r})")
        return 2
    except (OSError, ValueError, KeyError, TypeError, ImportError, DatasetIntegrityError) as exc:
        print(f"[FAIL] {exc}")
        return 2


if __name__ == "__main__":
    # On Windows redirected output otherwise inherits a legacy ANSI code page.
    if os.name == "nt":
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure") and not stream.isatty():
                stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
