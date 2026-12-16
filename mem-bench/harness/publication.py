"""Formal batch identity and comparison gates shared by the CLI report formats."""

from dataclasses import asdict
import json
import secrets
import sys

from harness.integrity import ManifestIntegrityError, RunManifest, sha256_path
from harness.run_identity import digest, machine_name, method_digest, system_name
from judges.judge_prompts import ANSWER_SYSTEM, ANSWER_USER_TEMPLATE, compute_full_templates_sha256
from scoring.eligibility import check_comparability
from scoring.models import AnswerConfigKey, CostConfigKey, JudgeConfigKey, QualificationStatus


def judge_configuration(root, engine):
    inputs = (
        "judges/llm_judge.py", "judges/calibration.py", "judges/evaluators.py",
        "judges/judge_prompts.py", "judges/text_norm.py", "judges/requirements.py", "harness/pipeline.py",
        "harness/run_identity.py",
        "scoring/strict_pass.py", "scoring/metrics_abcde.py", "scoring/eligibility.py",
        "spec/qualification_v021.json", "spec/rubric_v0.2.1.md",
        "harness/context_tap.py", "harness/state_replay.py", "harness/dataset_io.py", "adapters/text_facts.py",
        "scoring/exact.py", "scoring/models.py", "scoring/bootstrap.py", "scoring/multi_run.py",
    )
    client = getattr(engine, "client", None)
    return {
        "engine": f"{type(engine).__module__}.{type(engine).__qualname__}",
        "implementation": method_digest(engine.verify_answer_two_step),
        "model": getattr(engine, "judge_model", None),
        "revision": getattr(engine, "judge_model_version", None),
        "temperature": getattr(client, "temperature", None),
        "endpoint_sha256": digest(getattr(client, "proxy_base_url", None)),
        "parser": getattr(engine, "parser_version", None),
        "strict_parse": getattr(engine, "strict_parse", None),
        "retries": getattr(engine, "max_retries", None),
        "calibration": getattr(engine, "calibration_commitments", None),
        "prompts_sha256": compute_full_templates_sha256(),
        "environment_sha256": digest({
            "runtime": [sys.implementation.name, list(sys.version_info), system_name(), machine_name()],
            "files": {name: sha256_path(root / name) for name in inputs if (root / name).is_file()},
        }),
    }


def register_batch_failure(root):
    manifest = RunManifest.load(root, "formal-batch")
    manifest.record_digest(root / "batch_invalidated", "infrastructure_failure_rerun_required")


def prepare_judging_pass(root, identity, binding, *, resume, rejudge_only,
                         manifest=None, batch_id=None):
    """Freeze the batch plan before work starts. An explicit rejudge creates a new pass."""
    from harness.pipeline import atomic_write_json

    path = root / "00_judging_pass.json"
    if manifest is None:
        if root.is_symlink():
            raise ManifestIntegrityError("Formal batch state must be a real directory")
        if resume or rejudge_only:
            manifest = RunManifest.load(root, "formal-batch")
            if manifest.digest_of(root / "batch_invalidated"):
                raise ManifestIntegrityError("This batch was invalidated by an infrastructure failure. Use a fresh runs directory.")
            manifest.check_binding(binding)
        else:
            if root.exists() and any(root.iterdir()):
                raise ManifestIntegrityError("Formal batch already exists. Use --resume or a fresh runs directory")
            manifest = RunManifest(root, "formal-batch", binding)
    previous = None
    if resume or rejudge_only:
        manifest.verify_file(path)
        previous = json.loads(path.read_text(encoding="utf-8"))
        if batch_id is not None and batch_id != previous["batch_id"]:
            raise ManifestIntegrityError("Saved judgment belongs to a different formal batch")
        if not rejudge_only:
            if previous["judge"] != identity:
                raise ManifestIntegrityError("Judge configuration changed. Use --rejudge-only to open a new judgment pass")
            return previous
    state = {"batch_id": previous["batch_id"] if previous else batch_id or secrets.token_hex(32),
             "pass_id": secrets.token_hex(16), "judge": identity}
    atomic_write_json(path, state)
    manifest.record_file(path)
    return state


def comparison_identity(binding, judge, install, price_table):
    reader = binding["reader"]
    workload = digest({key: binding[key] for key in (
        "main_suite_sha256", "audit_suite_sha256", "migration_suite_sha256",
        "cost_question_plan", "run_plan", "profile", "formal",
    )})
    answer_key = AnswerConfigKey(
        model_id=reader["model"] or reader["engine"],
        model_version=reader["version"] or reader["implementation"],
        temperature=reader["temperature"] if reader["temperature"] is not None else 0.0,
        thinking_enabled=reader["thinking_enabled"],
        max_output_tokens=reader["max_output_tokens"],
        system_prompt_sha256=digest(ANSWER_SYSTEM),
        user_prompt_sha256=digest(ANSWER_USER_TEMPLATE),
        batch_mode="single",
        cutoff_protocol=digest({
            "reader": reader, "workload": workload, "protocol": "cutoff_before_answer",
        }),
        context_budget_tokens=binding["budget_tokens"],
    )
    judge_key = JudgeConfigKey(
        is_mechanical=False,
        model_version=judge["revision"] or judge["implementation"],
        temperature=judge["temperature"], prompt_sha256=judge["prompts_sha256"],
        review_prompt_sha256=judge["prompts_sha256"], env_digest=digest(judge),
        gold_version=workload, arbitration_version=judge["environment_sha256"],
    )
    environments = install.get("environment_evidence", {}).get("compatibility_environments", [])
    environment_key = {e["id"]: (e["host"], e["runtime"], e["platform"], e["image_sha256"]) for e in environments}
    matrix = digest([sorted(environment_key.values()),
                     sorted(environment_key[env] for env in install.get("install_environments") or [])])
    return {
        "track": "shared_reader_adapter", "workload_sha256": workload,
        "answer": asdict(answer_key), "judge": asdict(judge_key),
        "compatibility_matrix_sha256": matrix if environments else None,
        "cost_policy": {
            "price_table_version": price_table["price_table_version"],
            "currency": price_table["currency"],
            "fx_source_and_time": digest([price_table.get("fx_source"), price_table.get("fx_timestamp")]),
            "workload_spec": digest([workload, binding["price_table_sha256"], binding["model_profile"],
                                    binding["plugin_upstream"]]),
            "maintenance_cycle": "every_five_turns",
            "local_compute_rule": digest([price_table["local_resources"], binding["resource_monitor_sha256"]]),
            "cache_allocation_rule": digest(price_table.get("amortization_rules")),
        },
    }


def attach_cost_config(report, reference):
    identity = report["comparison_identity"]
    anchor = reference["raw_metrics"]
    if (anchor["u_ref_cny"] is None or anchor["effect_floor"] is None
            or not report["cost_verifiability"] or not all(row["cost_verifiable"] for row in report["cost_verifiability"])):
        identity["cost"] = None
        return
    ref = reference["plugin"]
    identity["cost"] = asdict(CostConfigKey(
        **identity["cost_policy"], ref_system_id=ref["plugin_id"],
        ref_system_version=digest([ref["version"], ref["commit_hash"], reference["build_configuration_sha256"],
                                   [row["ledger_commitment"] for row in reference["cost_verifiability"]]]),
        u_ref=float(anchor["u_ref_cny"]), effect_floor=float(anchor["effect_floor"]),
    ))


def comparison_permissions(report, reference, *, formal):
    left, right = report["comparison_identity"], reference["comparison_identity"]
    deny = {"can_compare_overall_leaderboard": False, "can_compare_quality_only": False,
            "can_rejudge_only": False, "requires_reanswer": False}
    states = {report["primary_status"], reference["primary_status"]}
    excluded = {QualificationStatus.INVALID_RUN.value, QualificationStatus.PENDING_REVIEW_DISPUTE.value}
    if formal:
        excluded.add(QualificationStatus.RISK_DOWNGRADED.value)
    if (states & excluded or report["pending_human_review_count"] or reference["pending_human_review_count"]):
        return {**deny, "action": "display_only", "reasons": ["invalid_or_pending_result"]}
    if (left["workload_sha256"], left["track"]) != (right["workload_sha256"], right["track"]):
        return {**deny, "action": "display_only", "reasons": ["workload_or_track_mismatch"]}
    verdict = check_comparability(
        AnswerConfigKey(**left["answer"]), AnswerConfigKey(**right["answer"]),
        JudgeConfigKey(**left["judge"]), JudgeConfigKey(**right["judge"]),
        CostConfigKey(**left["cost"]) if left.get("cost") is not None else None,
        CostConfigKey(**right["cost"]) if right.get("cost") is not None else None,
    )
    result = asdict(verdict)
    if formal and (left["compatibility_matrix_sha256"] is None
                   or left["compatibility_matrix_sha256"] != right["compatibility_matrix_sha256"]):
        result["can_compare_overall_leaderboard"] = False
        result["reasons"].append("compatibility_matrix_mismatch_or_unverified")
        if result["can_compare_quality_only"]:
            result["action"] = "quality_only_comparable_no_overall_rank"
    if formal and QualificationStatus.PENDING_REVIEW_STATISTICAL.value in states:
        result["can_compare_quality_only"] = False
        result["reasons"].append("paired_comparison_pending_statistical_review")
        if report["primary_status"] == QualificationStatus.PENDING_REVIEW_STATISTICAL.value:
            result["can_compare_overall_leaderboard"] = False
        result["action"] = "display_only" if not result["can_compare_overall_leaderboard"] else "same_scale_anchor_only"
    return result


def public_result(report):
    """Publish aggregates and commitments. Keep suite rows and trial evidence with the operator."""
    fields = (
        "result_directory", "isolation_mode", "harness_version", "formal_eligible", "formal_ineligible_reasons",
        "judge_stats", "state_mapping_sha256", "tokenizer_id", "judge_prompts_sha256", "report_type",
        "primary_status", "can_recommend", "can_rank_overall", "scores", "bootstrap_cis", "bootstrap_plan", "resource_summary", "diagnostics", "error_attribution", "e_data_provenance",
        "human_review_queue_size", "pending_human_review_count", "raw_metrics", "config_profile",
        "comparison_identity", "comparison_to_reference", "build_sha256", "build_configuration_sha256", "migration_counts",
    )
    result = {name: report[name] for name in fields}
    result["plugin"] = {name: report["plugin"][name] for name in ("plugin_id", "name", "version", "commit_hash")}
    result["install_and_compat"] = {
        key: report["install_and_compat"][key]
        for key in ("measurement_mode", "install_smoke_passed", "install_smoke_total",
                    "compat_matrix_passed", "compat_matrix_total", "per_run", "matrix_file_sha256", "signer_sha256")
        if key in report["install_and_compat"]
    }
    result["runs"] = [
        {key: row[key] for key in ("run_id", "score_a", "score_b", "score_c", "score_e", "strict_pass_count",
                                   "planned_count", "valid_response_count", "overall_coverage_rate")}
        for row in report["runs"]
    ]
    result["cost_verifiability"] = [
        {key: row[key] for key in ("run_id", "cost_verifiable", "disclosed_converted_cost_cny",
                                   "billing", "ledger_commitment")}
        for row in report["cost_verifiability"]
    ]
    return result
