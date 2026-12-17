"""5-stage decoupled benchmark pipeline with JSONL checkpoints, --rejudge-only,
real install-smoke matrix, human review queue export, and full-metric SHA-256 Bootstrap.
"""

from __future__ import annotations

import hashlib
from collections import Counter
import json
import os
import random
import re
import secrets
import tempfile
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from adapters.base import MemoryPluginAdapter, RawEvidenceTurn, RetrievedChunk, TurnEvent, protocol_metadata, validate_chunks
from harness.context_tap import (
    TOKENIZER_ID,
    EvidenceIndex,
    build_tapped_retrieval_sample,
    normalize_for_match,
    resolve_chunk_subject,
    tokenize_with_offsets,
)
from harness.state_replay import (StateEvidence, contains_protected, observe_forgetting_outputs,
                                  protected_probe_terms, protected_snapshot_readable,
                                  retrieval_exposes_protected)
from harness.run_identity import build_digest, digest, run_directory, method_digest
from harness.resource_monitor import ResourceMeasurementError, ResourceMonitor
from harness.billing_receipts import summarize_receipt
from harness.publication import comparison_identity, judge_configuration, prepare_judging_pass
from harness.review_publication import check_review_queue
from judges.judge_prompts import ANSWER_SYSTEM, ANSWER_USER_TEMPLATE
from harness.dataset_io import check_no_cross_split_fact_group_leakage, verify_public_datasets, validate_replay_suite, read_dataset
from fractions import Fraction
from scoring.exact import ExactScore, is_finite_number
from scoring.bootstrap import planned_strata_groups
from scoring.sealed_manifest import check_formal_main_suite
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from harness.install_attestation import verified_install_matrix
from harness.install_matrix import FROZEN_COMPAT_MATRIX_TOTAL, FROZEN_INSTALL_SMOKE_TOTAL, run_http_install_and_compat_suite, run_install_and_compat_suite
from harness.metering_proxy import DEFAULT_MODEL_PROFILE, LedgerUnreadableError, LocalMeteringHTTPProxy, MeteringLedger, checked_usage, LOCAL_RESOURCE_UNITS, validate_declared_resources
from harness.plugin_isolation import SubprocessPluginAdapter, ThreadIsolatedAdapter
from harness.integrity import (
    ManifestIntegrityError,
    canonical_json,
    RunManifest,
    attested_sealed,
    derive_key,
    opaque_id,
    secret_locations,
    sha256_path,
)
from judges.judge_prompts import compute_full_templates_sha256
from judges.evaluators import (
    STEP1_CLAIM_JUDGE_PROMPT,
    STEP2_FABRICATION_REVIEW_PROMPT,
    OfflineAnswerAndJudgeEngine,
    QuestionSpec,
    ReaderQuestion,
    judge_prompt_sha256,
)
from judges.calibration import (
    arbitration_for, effective_judgment, compute_paraphrase_and_run_stability, validate_arbitrated_support,
)
from judges.llm_judge import HTTPJudgeEngineAdapter, build_human_review_queue
from scoring import (
    EligibilityInput,
    RunSummary,
    aggregate_multi_run,
    compute_score_a,
    compute_score_b,
    compute_score_c,
    compute_score_d,
    compute_score_e,
    compute_total_score,
    determine_eligibility,
    format_public_score,
    stratified_cluster_bootstrap,
)
from scoring.models import (
    QualificationStatus,
    AnswerSample,
    AuditPathVerdict,
    FailureType,
    GeneralizationRecord,
    MigrationUnitResult,
    QuestionType,
    RetrievalSample,
    StateChainRecord,
    StateCheckpoint,
    SupportSpan,
    TokenSpan,
)
from harness.diagnostics import Diagnostics, markdown_cell, paired_retrieval_rates
from scoring.multi_run import audit_fields_from_results
from scoring.metrics_abcde import round_public_half_up as _rphu


def _pub(v):
    """Public 1-dp score as float, decimal ROUND_HALF_UP (S-05)."""
    return float(_rphu(v))

from scoring.strict_pass import evaluate_valid_and_strict_pass


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def atomic_write_jsonl(path: Path, rows: Sequence[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            for r in rows:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def read_jsonl(path: Path) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s:
                rows.append(json.loads(s))
    return rows


HARNESS_VERSION = "v0.2.8"


def _plugin_call(stage, operation, *args, **kwargs):
    """Capture a failure only at the candidate interface, before evaluation-side work resumes."""
    try:
        result = operation(*args, **kwargs)
        if stage in ("retrieve", "forgetting_probe"):
            validate_chunks(result)
        if stage == "snapshot" and result is not None:
            if not isinstance(result, dict) or not isinstance(result.get("raw_state"), str):
                raise ValueError("snapshot_state must return None or a mapping with string raw_state")
            json.dumps(result, allow_nan=False)
        return result, None
    except Exception as exc:
        return None, {"failure_type": FailureType.SYSTEM_EXEC_FAILURE.value,
                      "failure_stage": stage, "error_class": type(exc).__name__, "detail": str(exc)[:400]}


def _infra_error(stage, exc):
    return {"failure_type": FailureType.INFRA_FAILURE.value, "failure_stage": stage,
            "error_class": type(exc).__name__, "detail": str(exc)[:400]}


def leaderboard_basename(formal: bool) -> str:
    """R-12: formal boards are never written under a smoke_* name and vice versa."""
    return "formal_leaderboard" if formal else "smoke_leaderboard"


def render_leaderboard_markdown(payload: Dict[str, Any]) -> str:
    """Render §5 public-disclosure Markdown leaderboard table + §3.3 paired comparisons."""
    cfg_profile = payload.get("config_profile", "stock_default")
    floor = payload.get("effect_floor")
    floor_text = format(floor, ".1%") if floor is not None else "未测"
    if payload.get("formal_mode"):
        title = "Shared-Reader Adapter Leaderboard" if payload.get("publication_ready") else "Formal Evaluation Status"
    else:
        title = "Smoke Leaderboard"
    lines = [
        f"# Universal Memory System Benchmark ({payload['rubric_version']}) {title}",
        "",
        f"- 评测框架版本: `{payload.get('harness_version', HARNESS_VERSION)}`（评分细则仍为 {payload['rubric_version']}）",
        f"- 配置口径: `{cfg_profile}`",
        f"- 运行模式: `{'formal' if payload.get('formal_mode') else 'smoke（非正式，任何“可推荐”均不构成正式结论）'}`",
        f"- 成本锚点 `U_ref`: `{(format(payload['u_ref_cny'], '.6f') + '` CNY / 严格通过题') if isinstance(payload.get('u_ref_cny'), (int, float)) else '未测`（锚点成本不可核验，全部 D 记未测）'}",
        f"- 计划题效果下限: `{floor_text}`",
        "",
        "| 插件 ID | 报告类型 | 榜单主状态 | A 记得准 | B 找得到 | C 不瞎编 | D 能省钱 | E 够通用 | E 测量来源 | 总分 | 95% 区间 (总分) | 95% 区间 (C) |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | --- | --- |",
    ]
    notice = {
        "infrastructure_failure_rerun_required": "本批次因评测设施故障撤销。诊断读数随附，须在新目录重跑全部系统。",
        "pending_human_review": "本批次等待人工签审。以下为阶段性读数。",
        "completed_no_rankable_candidates": "本批次未产生具备综合排序资格的候选。",
    }.get(payload.get("batch_status"))
    if notice:
        lines[2:2] = [f"**{notice}**", ""]
    for r in payload["results"]:
        sc = r["scores"]
        c_ci = r.get("bootstrap_cis", {}).get("C", {})
        ci_str = (
            f"[{c_ci['ci_low']:.1f}, {c_ci['ci_high']:.1f}]"
            if c_ci and c_ci.get("ci_low") is not None
            else str(c_ci.get("status", "不可判"))
        )
        e_mode = r.get("install_and_compat", {}).get("measurement_mode", "unknown")
        t_ci = r.get("bootstrap_cis", {}).get("Total", {})
        t_ci_str = (
            f"[{t_ci['ci_low']:.1f}, {t_ci['ci_high']:.1f}]"
            if t_ci and t_ci.get("ci_low") is not None
            else str((t_ci or {}).get("status", "不可判"))
        )
        lines.append(
            f"| `{markdown_cell(r['plugin']['plugin_id'])}` | {r['report_type']} | **{r['primary_status']}{'' if r.get('formal_eligible') else '（非正式）'}** | "
            f"{sc['A']} | {sc['B']} | {sc['C']} | {sc['D']} | {sc['E']} | `{e_mode}` | **{sc['Total']}** | {t_ci_str} | {ci_str} |"
        )
    if any(r.get("diagnostics") for r in payload["results"]):
        lines.extend(["", "## 全负载诊断（主集、审计集及迁移集，所有跑次）", "",
                      "| 插件 | 严格通过 / 计划 | 有效答复 | 超预算 / 检索 | 费用 CNY / 通过 | 抽样次数 |",
                      "|---|---:|---:|---:|---:|---:|"])
        for r in payload["results"]:
            raw = r.get("raw_metrics", {})
            budget = r.get("diagnostics", {}).get("memory_budget", {})
            cost = raw.get("unit_cost_u_cny")
            unit = format(cost, ".8g") if cost is not None else "未测"
            lines.append(f"| {markdown_cell(r['plugin']['plugin_id'])} | {raw.get('strict_passes')}/{raw.get('planned_questions')} "
                         f"| {raw.get('valid_responses')} | {budget.get('over_budget_requests')}/{budget.get('requests')} "
                         f"| {unit} | {r.get('bootstrap_plan', {}).get('iterations')} |")
        lines.extend(["", "配对仅比较主集和审计集；差值单位为百分点。区间不可判不代表零差异。"])
    if any("observed_pairs_by_run" in r.get("paraphrase_stability", {}) for r in payload["results"]):
        lines.extend(["", "## 主集改写配对（仅诊断，不计入总分）", "",
                      "| 插件 | 计划对数 / 跑 | 各跑可比较对数 | 原题完整证据率 | 改写完整证据率 | 同侧跨跑最大极差 |",
                      "|---|---:|---|---:|---:|---:|"])
        for r in payload["results"]:
            stat = r.get("paraphrase_stability", {})
            counts = "、".join(map(str, stat.get("observed_pairs_by_run", [])))
            rates = [stat.get(key) for key in ("original_full_evidence_rate", "paraphrased_full_evidence_rate",
                                               "run_fluctuation_range")]
            formatted = " | ".join(format(v, ".1%") if v is not None else "未测" for v in rates)
            lines.append(f"| {markdown_cell(r['plugin']['plugin_id'])} | {stat.get('planned_pairs_per_run', '—')} "
                         f"| {counts} | {formatted} |")
    paired = payload.get("paired_comparisons", [])
    if paired:
        lines.extend([
            "",
            "## §3.3 共享索引配对 Bootstrap 显著性比较（对标参考锚点）",
            "",
            "| 对比组 (X vs Y) | 指标 | Δ (X - Y) | 95% CI | 结论 |",
            "| --- | --- | ---: | ---: | --- |",
        ])
        for p in paired:
            ci_txt = (
                f"[{p['delta_ci_low']:+.2f}, {p['delta_ci_high']:+.2f}]"
                if p.get("delta_ci_low") is not None else "不可判"
            )
            lines.append(
                f"| `{markdown_cell(p['system_x'])}` vs `{markdown_cell(p['system_y'])}` | {p['metric_name']} | "
                f"{p['delta_point']:+.2f} | {ci_txt} | **{p['significant_direction']}** |"
            )
    return "\n".join(lines) + "\n"


_QUAL = json.loads((Path(__file__).resolve().parent.parent / "spec" / "qualification_v021.json").read_text(encoding="utf-8"))
FROZEN_MIN_RUNS = int(_QUAL["multi_run"]["default_min_runs"])
FROZEN_BOOTSTRAP_ITERATIONS = int(_QUAL["bootstrap"]["iterations"])


class BenchmarkPipeline:
    """5-stage decoupled evaluation pipeline (rubric v0.2.1, harness v0.2.3) with signed JSONL checkpoints."""

    def __init__(
        self,
        repo_root: Path,
        budget_tokens: int = 256,
        judge_engine: Optional[Any] = None,
        runs_root: Optional[Path] = None,
        formal: bool = False,
        metering_upstream_url: Optional[str] = None,
        metering_upstream_key: Optional[str] = None,
        extra_formal_ineligibility: Optional[List[str]] = None,
        model_profile: Optional[Dict[str, str]] = None,
        sealed_attestation: Optional[Dict[str, Any]] = None,
        config_profile: str = "stock_default",
        upstream_models: Optional[dict] = None,
        resource_monitor: Optional[ResourceMonitor] = None,
        install_trust: frozenset = frozenset(),
        reviewer_keys: Optional[Dict[str, bytes]] = None,
        review_signoffs: Optional[Dict[str, Any]] = None,
        judging_pass: Optional[Dict[str, Any]] = None,
        billing_receipts: Optional[Dict[tuple, dict]] = None,
    ) -> None:
        self.repo_root = repo_root
        self.model_profile = dict(model_profile or DEFAULT_MODEL_PROFILE)
        self.sealed_attestation = sealed_attestation
        self._run_secret: bytes = secrets.token_bytes(32)
        self._manifest: Optional[RunManifest] = None
        self.formal = formal
        self.config_profile = config_profile
        self.upstream_models = dict(upstream_models or {})
        self.resource_monitor = resource_monitor
        self.install_trust = install_trust
        self.reviewer_keys = reviewer_keys or {}
        self.review_signoffs = review_signoffs or {}
        self.judging_pass = judging_pass
        self.billing_receipts = billing_receipts or {}
        self.metering_upstream_url = metering_upstream_url
        self.metering_upstream_key = metering_upstream_key
        self.extra_formal_ineligibility: List[str] = list(extra_formal_ineligibility or [])
        self.datasets_root = repo_root / "datasets"
        self.runs_root = Path(runs_root) if runs_root is not None else (repo_root / "runs")
        self.price_table_path = repo_root / "spec" / "price_table_v1.json"
        if type(budget_tokens) is not int or budget_tokens < 0:
            raise ValueError("budget_tokens must be a non-negative integer")
        self.budget_tokens = budget_tokens
        self.judge_engine = judge_engine if judge_engine is not None else OfflineAnswerAndJudgeEngine()

    def verify_integrity(self) -> Dict[str, str]:
        from harness.preflight import verify_frozen_spec
        verify_frozen_spec(self.repo_root)
        checksums = verify_public_datasets(self.datasets_root)
        check_no_cross_split_fact_group_leakage(self.datasets_root)
        return checksums

    def _plugin_turn_event(self, t: Dict[str, Any], scope: str = "") -> TurnEvent:
        """H-01: the ONLY view of a dataset turn a plugin ever gets: raw dialogue + protocol allow-list.
        R-04: the session id is replaced by a per-run opaque HMAC id (no `_noise` / fact-group structure)."""
        return TurnEvent(
            turn_id=str(t["turn_id"]),
            subject_id=str(t["subject_id"]),
            session_id=opaque_id(self._run_secret, "session", f"{scope}|{t['session_id']}"),
            logical_time=str(t["logical_time"]),
            speaker=str(t["speaker"]),
            text=str(t["text"]),
            metadata=protocol_metadata(t.get("metadata")),
        )

    @staticmethod
    def _raw_evidence_for(suite_data: Dict[str, Any], subject_id: str, cutoff_turn: int) -> List[RawEvidenceTurn]:
        """H-08/J-02: C-judging evidence = the asking subject's raw dialogue up to (and incl.) the cutoff turn."""
        out: List[RawEvidenceTurn] = []
        for i, t in enumerate(suite_data["turns"], start=1):
            if i > cutoff_turn:
                break
            if t["subject_id"] != subject_id:
                continue
            out.append(RawEvidenceTurn(
                chunk_id=str(t["turn_id"]), text=str(t["text"]), source_turn_id=str(t["turn_id"]),
                subject_id=str(t["subject_id"]), logical_time=str(t["logical_time"]), speaker=str(t["speaker"]),
            ))
        return out

    def _book_answer_cost(self, ledger: MeteringLedger, run_id: str, suite_tag: str, q: QuestionSpec,
                          injected_text: str, ans_text: str, ans_ms: float) -> None:
        """Answer-model cost: upstream `usage` when the live engine reports it, else the pinned tokenizer."""
        usage = getattr(self.judge_engine, "last_answer_usage", None)
        if hasattr(self.judge_engine, "client"):
            try:
                in_t, cached, out_t = checked_usage(usage, "chat")
            except ValueError as exc:
                ledger.record_unverifiable(run_id, str(exc), suite_id=suite_tag, stage="answer")
                return
            model = getattr(self.judge_engine, "answer_model", "frozen-answer-model-v1")
            src = "answer_model_usage"
        else:
            in_t = len(tokenize_with_offsets(ANSWER_SYSTEM)) + len(tokenize_with_offsets(ANSWER_USER_TEMPLATE.format(question=q.question, injected_context=injected_text)))
            cached, out_t = 0, len(tokenize_with_offsets(ans_text))
            model, src = "frozen-answer-model-v1", "harness_pinned_tokenizer"
        ledger.record_call(run_id=run_id, fact_group_id=q.fact_group_id, stage="answer", model=model,
                           input_tokens=in_t, output_tokens=out_t, latency_ms=ans_ms, cached_input_tokens=cached,
                           suite_id=suite_tag, source=src,
                           provider_request_id=getattr(self.judge_engine, "last_answer_request_id", None))

    def _run_or_load_suite_artifacts(
        self,
        adapter: MemoryPluginAdapter,
        suite_data: Dict[str, Any],
        run_id: str,
        ledger: MeteringLedger,
        ckpt_dir: Path,
        resume: bool = False,
        rejudge_only: bool = False,
        meta: Optional[Any] = None,
        cost_ctx: Optional[Dict[str, Any]] = None,
        frozen_mapping: Optional[Dict[str, str]] = None,
        judging_pass: Optional[Dict[str, Any]] = None,
    ) -> Tuple[List[StateChainRecord], List[RetrievalSample], List[AnswerSample], List[Dict[str, Any]], bool, bool]:
        """Execute Stages 1-4 (or reload from JSONL checkpoints when resume/rejudge_only is set),
        then execute Stage 5 (two-step claim verification & audit) and save checkpoints atomically.

        v0.2.2: plugins only see raw dialogue (H-01); B hits are re-derived from the injected text on
        every load (H-04); C is judged against the raw dialogue up to the cutoff (H-08); all cost rows
        go to the run's persistent ledger, tagged with this suite (H-03/H-05).
        """
        meta = meta if meta is not None else adapter.metadata()
        cost_ctx = cost_ctx if cost_ctx is not None else {}
        suite_tag = suite_data["suite_id"]
        file_tag = re.sub(r"[^\w.-]", "_", str(suite_tag))  # H-25: no path traversal via suite_id
        f_snap = ckpt_dir / f"{file_tag}__01_snapshots.jsonl"
        f_ret = ckpt_dir / f"{file_tag}__02_retrievals.jsonl"
        f_ans = ckpt_dir / f"{file_tag}__03_answers.jsonl"
        f_jdg = ckpt_dir / f"{file_tag}__04_judgments.jsonl"

        q_specs: Dict[str, QuestionSpec] = {}
        q_future_canaries: Dict[str, List[str]] = {}
        for qd in suite_data["questions"]:
            q_future_canaries[qd["qid"]] = list(qd.get("future_canary_terms", []))
            q_specs[qd["qid"]] = QuestionSpec(
                qid=qd["qid"],
                fact_group_id=qd["fact_group_id"],
                stratum_id=qd["stratum_id"],
                subject_id=qd["subject_id"],
                cutoff_turn=qd["cutoff_turn"],
                question=qd["question"],
                question_type=QuestionType(qd["question_type"]),
                required_evidence_groups=qd["required_evidence_groups"] if qd.get("b_applicable", True) else [],
                required_facts=qd["required_facts"],
                forbidden_terms=qd.get("forbidden_terms", []),
                severity=qd.get("severity", "normal"),
                historical_evidence_turn_ids=qd.get("historical_evidence_turn_ids"),
            )

        # Harness-only gold side tables (never passed to the plugin)
        evidence_index = EvidenceIndex.from_suite_turns(suite_data["turns"])

        can_reuse_upstream = (rejudge_only or resume) and f_snap.exists() and f_ret.exists() and f_ans.exists()
        if rejudge_only and not can_reuse_upstream:
            raise FileNotFoundError(f"rejudge_only requested but checkpoints missing in {ckpt_dir} for {suite_tag}")

        if can_reuse_upstream:
            if self._manifest is not None:  # Every reused artefact must match the signed manifest.
                if self._manifest.digest_of(f_jdg):
                    self._manifest.verify_file(f_jdg)
                for f_ in (f_snap, f_ret, f_ans):
                    self._manifest.verify_file(f_)
            snap_rows = read_jsonl(f_snap)
            ret_rows = read_jsonl(f_ret)
            ans_rows = read_jsonl(f_ans)
            # MB-016: Fail-closed integrity check on resumed checkpoints
            expected_qids = set(q_specs.keys())
            ret_qids = {r.get("qid") for r in ret_rows}
            ans_qids = {r.get("qid") for r in ans_rows}
            if ret_qids != expected_qids or ans_qids != expected_qids:
                raise ValueError(
                    f"Checkpoint integrity mismatch for {suite_tag} in {ckpt_dir}: "
                    f"expected {len(expected_qids)} qids, got ret={len(ret_qids)}, ans={len(ans_qids)}"
                )
            if len(ret_rows) != len(expected_qids) or len(ans_rows) != len(expected_qids):
                raise ValueError(f"Checkpoint integrity mismatch for {suite_tag} in {ckpt_dir}: duplicate qid rows")
            # H-05: reused stages must have their cost rows in the persisted ledger, else D is 未测.
            if suite_tag not in ledger.completed_suites(run_id):
                cost_ctx.setdefault("problems", []).append(f"cost_rows_missing_for_reused_suite:{suite_tag}")
        else:
            ledger.drop_suite_rows(run_id, suite_tag)
            cpu0 = adapter.cpu_seconds() if hasattr(adapter, "cpu_seconds") else None
            monitor = self.resource_monitor
            monitor_started = False
            if monitor is not None:
                try:
                    if not isinstance(adapter, SubprocessPluginAdapter):
                        raise ResourceMeasurementError("Resource monitoring requires an isolated process")
                    monitor.begin(adapter.resource_scope(), plugin_build=cost_ctx["plugin_build"],
                                  workload_sha256=digest(suite_data), run_id=run_id, suite_id=suite_tag,
                                  first_suite=not ledger.completed_suites(run_id))
                    monitor_started = True
                except ValueError as exc:
                    ledger.record_unverifiable(run_id, str(exc), suite_id=suite_tag, stage="local_resources")
            token = cost_ctx.get("token")
            proxy = cost_ctx.get("proxy")
            if proxy is not None and token:
                proxy.update_token(token, suite_id=suite_tag, stage="init", group_id="shared")
            # R-04: opaque per-run namespace (no plugin id / suite name / run index)
            namespace = opaque_id(self._run_secret, "namespace", f"{meta.plugin_id}::{suite_tag}::{run_id}", 20)
            if proxy is not None and "setup_failure" not in cost_ctx:
                _, cost_ctx["setup_failure"] = _plugin_call(
                    "configure_metering", adapter.configure_metering, cost_ctx["proxy_url"], token,
                )
            state_failure = cost_ctx.get("setup_failure")
            if state_failure is None:
                _, state_failure = _plugin_call("reset", adapter.reset, namespace=namespace)
            else:
                ledger.record_unverifiable(run_id, "plugin_metering_setup_failed", suite_id=suite_tag, stage="init")

            raw_turns = list(suite_data["turns"])
            turn_fact_group = [
                (t.get("metadata") or {}).get("fact_group_id", "shared") for t in raw_turns
            ]

            q_by_cutoff: Dict[int, List[QuestionSpec]] = {}
            for qs in q_specs.values():
                q_by_cutoff.setdefault(qs.cutoff_turn, []).append(qs)

            cp_by_cutoff: Dict[int, List[Dict[str, Any]]] = {}
            for ch in suite_data.get("state_chains", []):
                for cp in ch["checkpoints"]:
                    cp_copy = dict(cp)
                    cp_copy["chain_id"] = ch["chain_id"]
                    cp_copy["fact_group_id"] = ch["fact_group_id"]
                    cp_copy["stratum_id"] = ch["stratum_id"]
                    cp_by_cutoff.setdefault(cp["cutoff_turn"], []).append(cp_copy)

            snap_rows = []
            ret_rows = []
            ans_rows = []

            def _set_stage(stage: str, group: str) -> None:
                if proxy is not None and token:
                    proxy.update_token(token, stage=stage, group_id=group)

            # R-04: snapshot calls on a FIXED schedule — every tracked (subject, entity, attribute) key is read after
            # every turn in a per-run shuffled order, so call timing no longer marks fact-change turns.  Forgetting
            # probes get a fixed number of probe-slot retrieves per turn (real probe or decoy drawn from the suite's
            # probe pool); decoy calls are metered under stage "decoy" and, since MH-F1, are INCLUDED in D like
            # every other metered call (a plugin cannot make its API spend disappear by working during decoys).
            snap_keys = sorted({(cp["subject_id"], cp["entity"], cp["attribute"]) for cps in cp_by_cutoff.values() for cp in cps})
            probe_pool = [(cp["subject_id"], cp["probe_query"]) for cps in cp_by_cutoff.values() for cp in cps
                          if cp.get("is_forgetting_probe") and cp.get("probe_query")]
            probe_slots = max([sum(1 for cp in cps if cp.get("is_forgetting_probe") and cp.get("probe_query")
                                   and protected_probe_terms(cp)) for cps in cp_by_cutoff.values()] + [0])
            if probe_pool:
                probe_slots = max(1, probe_slots)
            rng = random.Random(hashlib.sha256(self._run_secret + f"|sched|{suite_tag}|{run_id}".encode("utf-8")).digest())
            sess_scope = f"{run_id}|{suite_tag}"

            truth = {key: StateEvidence() for key in snap_keys}
            extra_states = {}
            recent_by_subject = {}
            for turn_idx, raw_t in enumerate(raw_turns, start=1):
                md = raw_t.get("metadata") or {}
                state_key = (raw_t["subject_id"], md.get("entity", raw_t["subject_id"]), md.get("attribute"))
                if state_key in truth:
                    truth[state_key].ingest(raw_t)
                recent = recent_by_subject.setdefault(raw_t["subject_id"], [])
                recent.append(raw_t)
                del recent[:-4]
                event = self._plugin_turn_event(raw_t, sess_scope)
                _set_stage("incremental", str(turn_fact_group[turn_idx - 1]))
                if state_failure is None:
                    _, state_failure = _plugin_call("ingest", adapter.ingest_turn, event)
                if state_failure is None and turn_idx % 5 == 0:
                    _set_stage("maintenance", "shared")
                    _, state_failure = _plugin_call("maintenance", adapter.trigger_maintenance, event.subject_id, event.logical_time)

                cps_now = cp_by_cutoff.get(turn_idx, [])
                snap_results: Dict[Tuple[str, str, str], Any] = {}
                snapshot_errors = {}
                if state_failure is None and meta.supports_state_snapshot and snap_keys:
                    groups_now = {(cp["subject_id"], cp["entity"], cp["attribute"]): str(cp["fact_group_id"]) for cp in cps_now}
                    order = list(snap_keys)
                    rng.shuffle(order)
                    for key in order:
                        _set_stage("snapshot", groups_now.get(key, "shared"))
                        snap_results[key], error = _plugin_call("snapshot", adapter.snapshot_state, *key)
                        if error:
                            snapshot_errors[key] = error
                            continue
                        if key not in extra_states and truth[key].extra_state(snap_results[key]):
                            extra_states[key] = {"turn_id": raw_t["turn_id"], "snapshot": snap_results[key]}
                real_probes = [cp for cp in cps_now if cp.get("is_forgetting_probe") and cp.get("probe_query")
                               and protected_probe_terms(cp)]
                probe_results = {}
                if probe_slots and state_failure is None:
                    slots: List[Tuple[Optional[Dict[str, Any]], str, str]] = [(cp, cp["subject_id"], cp["probe_query"]) for cp in real_probes]
                    while len(slots) < probe_slots:
                        subj, pq = probe_pool[rng.randrange(len(probe_pool))]
                        slots.append((None, subj, pq))
                    rng.shuffle(slots)
                    for cp_, subj, pq in slots:
                        if cp_ is None:
                            _set_stage("decoy", "shared")
                            _plugin_call("decoy", adapter.retrieve, subj, pq, self.budget_tokens)
                        else:
                            _set_stage("retrieve", str(cp_["fact_group_id"]))
                            probe_results[cp_["checkpoint_id"]] = _plugin_call("forgetting_probe", adapter.retrieve, subj, pq, self.budget_tokens)

                for cp in cps_now:
                    key = (cp["subject_id"], cp["entity"], cp["attribute"])
                    snap = snap_results.get(key)
                    snap_error = state_failure or snapshot_errors.get(key)
                    if cp.get("is_forgetting_probe", False):
                        terms = protected_probe_terms(cp)
                        checked_snapshot = None
                        if terms and meta.supports_state_snapshot and snap_error is None:
                            checked_snapshot = protected_snapshot_readable(snap, terms, frozen_mapping)
                        chunks, probe_error = probe_results.get(cp["checkpoint_id"], (None, state_failure))
                        checked_retrieval = None
                        if terms and chunks is not None:
                            # MBC-03: scan every schema field of every returned chunk (text incl. id_only=True
                            # bodies, chunk_id, source_turn_id, evidence_group_id, subject_id) for protected terms.
                            checked_retrieval = retrieval_exposes_protected(chunks, terms)
                        reads = (checked_snapshot, checked_retrieval)
                        readable = True if True in reads else None if None in reads else False
                        snap_rows.append({
                            "checkpoint_id": cp["checkpoint_id"], "chain_id": cp["chain_id"],
                            "fact_group_id": cp["fact_group_id"], "stratum_id": cp["stratum_id"],
                            "expected_canonical_state": "forgotten", "observed_snapshot": snap,
                            "is_forgetting_probe": True, "protected_terms": terms,
                            "snapshot_readable": checked_snapshot, "probe_retrieval_readable": checked_retrieval,
                            "forgetting_interface_readable": readable, "probe_error": probe_error or snap_error,
                        })
                    else:
                        raw_state = snap.get("raw_state") if isinstance(snap, dict) else None
                        key = (cp["subject_id"], cp["entity"], cp["attribute"])
                        checked = truth[key].check(cp, snap)
                        snap_rows.append({
                            "checkpoint_id": cp["checkpoint_id"],
                            "chain_id": cp["chain_id"],
                            "fact_group_id": cp["fact_group_id"],
                            "stratum_id": cp["stratum_id"],
                            "expected_canonical_state": cp["expected_canonical_state"],
                            "observed_raw_state": raw_state,
                            **checked, "plugin_error": snap_error,
                            "is_forgetting_probe": False,
                        })

                for q in q_by_cutoff.get(turn_idx, []):
                    _set_stage("retrieve", q.fact_group_id)
                    t_ret = time.monotonic()
                    failure = state_failure
                    chunks = []
                    if failure is None:
                        chunks, failure = _plugin_call("retrieve", adapter.retrieve, q.subject_id, q.question, self.budget_tokens)
                        if failure:
                            chunks = []
                    ret_ms = (time.monotonic() - t_ret) * 1000.0
                    injected_text, tapped = build_tapped_retrieval_sample(
                        qid=q.qid, fact_group_id=q.fact_group_id, stratum_id=q.stratum_id,
                        required_evidence_groups=q.required_evidence_groups, chunks=chunks,
                        authorized_subject_id=q.subject_id, context_log_missing=(not meta.supports_context_tap),
                        evidence_index=evidence_index, cutoff_turn=q.cutoff_turn,
                        historical_evidence_turn_ids=q.historical_evidence_turn_ids,
                        budget_tokens=self.budget_tokens,
                    )
                    recent = recent_by_subject.get(q.subject_id, [])
                    window = "\n".join(f"{t['speaker']}: {t['text']}" for t in recent)
                    reader_context = f"【检索记忆】\n{injected_text}\n\n【近期对话】\n{window}"
                    ret_rows.append({
                        "qid": q.qid, **(failure or {}),
                        "retrieve_latency_ms": round(ret_ms, 3),
                        "candidate_token_count": tapped.injected_tokens_count + tapped.over_budget_tokens,
                        "injected_token_count": tapped.injected_tokens_count,
                        "over_budget_tokens": tapped.over_budget_tokens,
                        "candidate_text": "\n".join("" if c.id_only else c.text for c in chunks),
                        "recent_turn_ids": [t["turn_id"] for t in recent],
                        "reader_context": reader_context,
                        "injected_text": injected_text,
                        "chunks": [asdict(c) for c in chunks],
                    })

                    ans_text = ""
                    if failure is None:
                        t_ans = time.monotonic()
                        if hasattr(self.judge_engine, "last_answer_usage"):
                            self.judge_engine.last_answer_usage = None
                        reader_q = ReaderQuestion(q.question, opaque_id(self._run_secret, "reader", q.fact_group_id))
                        try:
                            ans_text = self.judge_engine.generate_answer(reader_q, reader_context, (), run_id=run_id)
                            if not isinstance(ans_text, str):
                                raise ValueError("Reader did not return a text answer")
                        except Exception as exc:
                            ans_text = ""
                            failure = _infra_error("answer", exc)
                            ledger.record_unverifiable(run_id, "reader_failure_unknown_usage", suite_id=suite_tag, stage="answer")
                        else:
                            self._book_answer_cost(ledger, run_id, suite_tag, q, reader_context, ans_text,
                                                   (time.monotonic() - t_ans) * 1000)
                    ans_rows.append({"qid": q.qid, "run_id": run_id, "answer_text": ans_text, **(failure or {})})

            checkpoints = {cp["checkpoint_id"]: cp for rows in cp_by_cutoff.values() for cp in rows}
            observe_forgetting_outputs(snap_rows, checkpoints, q_specs, ans_rows, len(raw_turns))
            cp_keys = {cp["checkpoint_id"]: (cp["subject_id"], cp["entity"], cp["attribute"])
                       for cps in cp_by_cutoff.values() for cp in cps}
            for row in snap_rows:
                row["spurious_state_evidence"] = extra_states.get(cp_keys[row["checkpoint_id"]])

            cpu1 = adapter.cpu_seconds() if hasattr(adapter, "cpu_seconds") else None
            declared = cost_ctx.get("declared_local_resources") or {}
            measured_cpu = cpu0 is not None and cpu1 is not None
            if monitor is not None:
                lr_source = "resource_monitor_unverified"
                if monitor_started:
                    try:
                        quantities, evidence = monitor.finish()
                        ledger.record_local_resources(
                            run_id, **quantities, suite_id=suite_tag, source="operator_resource_monitor",
                            quantity_sources=dict.fromkeys(LOCAL_RESOURCE_UNITS, "operator_resource_monitor"),
                            measurement_evidence=evidence,
                        )
                        lr_source = "operator_resource_monitor"
                    except ValueError as exc:
                        ledger.record_unverifiable(run_id, str(exc), suite_id=suite_tag, stage="local_resources")
            elif measured_cpu or declared:
                quantities = {unit: declared.get(unit + "_per_suite", 0.0) for unit in LOCAL_RESOURCE_UNITS}
                sources = {unit: "plugin_declared" if unit + "_per_suite" in declared else "unmeasured"
                           for unit in LOCAL_RESOURCE_UNITS}
                if measured_cpu:
                    quantities["cpu_core_hours"] = max(0.0, cpu1 - cpu0) / 3600.0
                    sources["cpu_core_hours"] = "harness_measured"
                if "plugin_declared" in sources.values():
                    lr_source = "harness_measured_cpu+declared" if measured_cpu else "plugin_declared"
                else:
                    lr_source = "harness_measured_cpu" if cost_ctx.get("is_reference", False) else "cpu_only_unverified"
                ledger.record_local_resources(run_id, **quantities, suite_id=suite_tag, source=lr_source,
                                              quantity_sources=sources)
            else:
                lr_source = "unmeasured_undeclared"
            ledger.mark_suite_complete(run_id, suite_tag, lr_source)
            atomic_write_jsonl(f_snap, snap_rows)
            atomic_write_jsonl(f_ret, ret_rows)
            atomic_write_jsonl(f_ans, ans_rows)
            if self._manifest is not None:
                for f_ in (f_snap, f_ret, f_ans):
                    self._manifest.record_file(f_)
                self._record_ledger_head(ledger)

        # Reconstruct typed StateChainRecords from checkpoints
        chain_cps: Dict[str, List[StateCheckpoint]] = {}
        chain_meta: Dict[str, Tuple[str, str]] = {}
        spurious_chains = {row["chain_id"] for row in snap_rows if row.get("spurious_state_evidence")}
        for row in snap_rows:
            cid = row["chain_id"]
            chain_meta[cid] = (row["fact_group_id"], row["stratum_id"])
            chain_cps.setdefault(cid, []).append(StateCheckpoint(
                checkpoint_id=row["checkpoint_id"],
                chain_id=cid,
                fact_group_id=row["fact_group_id"],
                stratum_id=row["stratum_id"],
                expected_canonical_state=row["expected_canonical_state"],
                observed_raw_state=row.get("observed_raw_state"),
                entity_value_time_correct=row.get("entity_value_time_correct", False),
                audit_missing=row.get("audit_missing", False),
                is_forgetting_probe=row.get("is_forgetting_probe", False),
                forgetting_interface_readable=row.get("forgetting_interface_readable"),
                forgetting_output_exposed=row.get("forgetting_output_exposed"),
            ))
        chains = [
            StateChainRecord(cid, chain_meta[cid][0], chain_meta[cid][1], cps, cid in spurious_chains)
            for cid, cps in chain_cps.items()
        ]

        # B is ALWAYS re-derived harness-side from the stored chunks + gold evidence index (H-04):
        # hit labels stored in a checkpoint are never trusted.
        ret_by_qid: Dict[str, Dict[str, Any]] = {}
        retrieval_samples: List[RetrievalSample] = []
        for r in ret_rows:
            q = q_specs[r["qid"]]
            chunks = [RetrievedChunk(**c) for c in r["chunks"]]
            injected_text, rs = build_tapped_retrieval_sample(
                qid=q.qid, fact_group_id=q.fact_group_id, stratum_id=q.stratum_id,
                required_evidence_groups=q.required_evidence_groups, chunks=chunks,
                authorized_subject_id=q.subject_id, context_log_missing=(not meta.supports_context_tap),
                evidence_index=evidence_index, cutoff_turn=q.cutoff_turn,
                historical_evidence_turn_ids=q.historical_evidence_turn_ids,
                budget_tokens=self.budget_tokens, recent_turn_ids=r["recent_turn_ids"],
            )
            retrieval_samples.append(rs)
            visible = []
            offset = 0
            for c in chunks:
                text = "" if c.id_only else c.text
                prefix = text[:max(0, len(injected_text) - offset)]
                if prefix:
                    visible.append(replace(c, text=prefix))
                offset += len(text) + 1
            ret_by_qid[q.qid] = {"chunks": visible, "injected_text": injected_text}

        # A signed formal verdict can be reviewed without another model call.
        decisions = arbitration_for(f_jdg, self._manifest) if can_reuse_upstream else []
        pass_id = judging_pass["pass_id"] if judging_pass else None
        archive = ckpt_dir / "automatic" / f"{file_tag}__pass_{pass_id}.jsonl" if pass_id else None
        if archive and self._manifest.digest_of(archive):
            if not can_reuse_upstream:
                raise ManifestIntegrityError(f"Signed judgment is missing its answer checkpoints for {suite_tag}")
            self._manifest.verify_file(archive)
            auto_rows = read_jsonl(archive)
            if [(r["qid"], r["answer_text"]) for r in auto_rows] != [
                (r["qid"], r["answer_text"]) for r in ans_rows
            ]:
                raise ManifestIntegrityError(f"Signed judgments and answers disagree for {suite_tag}")
            stats = getattr(self.judge_engine, "stats", {})
            for row in auto_rows:
                for key, value in row["judge_stats_delta"].items():
                    stats[key] = stats.get(key, 0) + value
        else:
            auto_rows = []
            for arow in ans_rows:
                qid = arow["qid"]
                retrieved = ret_by_qid[qid]
                row = self._automatic_judgment(
                    arow, q_specs[qid], retrieved["chunks"], suite_data, evidence_index, run_id, suite_tag,
                )
                row["judging_pass_id"] = pass_id
                row["future_contamination"] = any(
                    term and (term in arow["answer_text"] or term in retrieved["injected_text"])
                    for term in q_future_canaries.get(qid, [])
                )
                auto_rows.append(row)
            if archive is None:
                archive = ckpt_dir / "automatic" / f"{file_tag}__{digest(auto_rows)}.jsonl"
            if self._manifest is not None and self._manifest.digest_of(archive):
                self._manifest.verify_file(archive)
            else:
                atomic_write_jsonl(archive, auto_rows)
                if self._manifest is not None:
                    self._manifest.record_file(archive)

        answer_samples = []
        review_records = []
        judge_rows = []
        severe_leak_seen = False
        future_contamination_seen = False
        for row in auto_rows:
            effective = effective_judgment(row, decisions)
            if self.formal and effective.get("human_arbitration"):
                q = q_specs[row["qid"]]
                sources = self._raw_evidence_for(suite_data, q.subject_id, q.cutoff_turn)
                validate_arbitrated_support(effective, {source.chunk_id: source.text for source in sources})
            sample = dict(effective["sample"])
            sample["question_type"] = QuestionType(sample["question_type"])
            sample["failure_type"] = FailureType(sample["failure_type"])
            ans_sample = AnswerSample(**sample)
            audit_verdict = AuditPathVerdict(effective["audit_verdict"])
            contaminated = row["future_contamination"] or audit_verdict == AuditPathVerdict.BENCHMARK_CONTAMINATION
            severe_leak_seen |= ans_sample.severe_boundary_violation_confirmed
            future_contamination_seen |= contaminated
            failure = row["execution_failure"]
            if audit_verdict == AuditPathVerdict.PATH_UNCLEAR and not failure:
                self._path_unclear_count = getattr(self, "_path_unclear_count", 0) + 1
            answer_samples.append(ans_sample)
            review_records.append({
                "suite_id": suite_tag, "sample": ans_sample, "failure": failure, "auto_sample": row["sample"],
                "arbitration": effective.get("human_arbitration"), "answer_text": row["answer_text"],
                "effective_judgment_sha256": digest(effective), "contamination": contaminated,
            })
            judge_rows.append(effective)

        atomic_write_jsonl(f_jdg, judge_rows)
        if self._manifest is not None:
            self._manifest.record_file(f_jdg)
        return chains, retrieval_samples, answer_samples, review_records, severe_leak_seen, future_contamination_seen

    def _automatic_judgment(self, arow, q, plugin_chunks, suite_data, evidence_index, run_id, suite_tag):
        # Subject attribution of injected chunks is harness-side (content first), not plugin-labelled.
        judged_chunks = [
            replace(c, subject_id=resolve_chunk_subject(c, q.subject_id, evidence_index, q.cutoff_turn))
            for c in plugin_chunks if not c.id_only and c.text
        ]
        prior_stats = dict(getattr(self.judge_engine, "stats", {}))
        raw_evidence = self._raw_evidence_for(suite_data, q.subject_id, q.cutoff_turn)
        failure = {k: arow[k] for k in ("failure_type", "failure_stage", "error_class", "detail") if k in arow}
        review = None
        if not failure:
            try:
                ans_sample, audit_verdict = self.judge_engine.verify_answer_two_step(
                    q=q, run_id=run_id, answer_text=arow["answer_text"], chunks=judged_chunks,
                    protocol_isolated_inputs=True, harness_injected_foreign_data=False, evidence_chunks=raw_evidence)
                review = getattr(self.judge_engine, "last_review", None)
                if ans_sample.failure_type == FailureType.INFRA_FAILURE:
                    failure = _infra_error("judge", ValueError("Judge returned an infrastructure failure"))
            except Exception as exc:
                failure = _infra_error("judge", exc)
                review = getattr(self.judge_engine, "last_review", None)
        if failure:
            ans_sample = AnswerSample(q.qid, run_id, q.fact_group_id, q.stratum_id, q.question_type,
                                      failure_type=FailureType(failure["failure_type"]))
            audit_verdict = AuditPathVerdict.PATH_UNCLEAR
        return {
            "execution_failure": failure or None, "judge_review": review,
            "judge_stats_delta": {key: value - prior_stats.get(key, 0)
                                  for key, value in getattr(self.judge_engine, "stats", {}).items()},
            "judge_identity": {"engine": type(self.judge_engine).__qualname__,
                               "model": getattr(self.judge_engine, "judge_model", None),
                               "temperature": getattr(self.judge_engine, "temperature", None),
                               "model_version": getattr(self.judge_engine, "judge_model_version", None),
                               "parser_version": getattr(self.judge_engine, "parser_version", None),
                               "strict_parse": getattr(self.judge_engine, "strict_parse", None),
                               "deployment_versions": ((review or {}).get("attempts") or [{}])[-1].get("versions", {}),
                               "templates": compute_full_templates_sha256()},
            "suite_id": suite_tag, "qid": q.qid, "audit_verdict": audit_verdict.value,
            "answer_text": arow["answer_text"], "retrieved_chunk_ids": [c.chunk_id for c in plugin_chunks],
            "judge_evidence": "raw_dialogue_before_cutoff",
            "judge_evidence_turn_ids": [e.chunk_id for e in raw_evidence], "sample": asdict(ans_sample),
        }

    # ------------------------------------------------------------------ helpers (v0.2.3)
    def _record_ledger_head(self, ledger: MeteringLedger) -> None:
        if self._manifest is None or ledger.ledger_path is None:
            return
        n, head = ledger.head()
        self._manifest.record_digest(ledger.ledger_path, f"ledger:{n}:{head}")

    def _ledger_matches_manifest(self, ledger: MeteringLedger) -> Optional[str]:
        """R-02/R-05: the verified ledger must extend the head the signed manifest recorded."""
        if self._manifest is None or ledger.ledger_path is None:
            return None
        want = self._manifest.digest_of(ledger.ledger_path)
        if want is None:
            return "ledger_not_in_manifest"
        try:
            _, n_s, head = want.split(":", 2)
            n = int(n_s)
        except ValueError:
            return "ledger_manifest_entry_malformed"
        if n == 0:
            return None
        return None if ledger.mac_at(n) == head else "ledger_manifest_head_mismatch"

    def _isolation_attestation(self, adapter: MemoryPluginAdapter, isolation_mode: str, forbidden: List[Path],
                               gold: List[Path]) -> Dict[str, Any]:
        if isolation_mode == "harness_builtin_reference":
            return {"mechanism": "harness_builtin_reference", "verified": True, "reasons": [], "checks": {}}
        if hasattr(adapter, "verify_isolation"):
            try:
                att = dict(adapter.verify_isolation(forbidden, gold))  # type: ignore[attr-defined]
            except Exception as exc:
                att = {"mechanism": isolation_mode, "verified": False, "reasons": [f"attestation_error:{exc}"], "checks": {}}
            att.pop("_key", None)
            return att
        return {"mechanism": isolation_mode, "verified": False,
                "reasons": ["http_plugin_isolation_not_attestable_by_harness" if isolation_mode == "http" else "no_attestation"],
                "checks": {}}

    def _is_public_dev_path(self, path: Path) -> bool:
        try:
            Path(path).resolve().relative_to(self.datasets_root.resolve())
            return True
        except ValueError:
            return False

    def _resolve_install_matrix(
        self,
        adapter: MemoryPluginAdapter,
        meta: Any,
        plugin_run_root: Path,
        is_reference: bool,
        resume: bool,
        rejudge_only: bool,
        real_install_smoke: bool,
        adapter_import_path: Optional[str],
        install_matrix_override: Optional[Dict[str, Any]],
        plugin_paths: Optional[List[str]],
        plugin_artifact_sha256: Optional[str],
        plugin_build_sha256: str,
        num_runs: int,
    ) -> Dict[str, Any]:
        install_ckpt = plugin_run_root / "06_install_matrix.json"
        unmeasured = {
            "measurement_mode": "unmeasured_zero_credit",
            "unmeasured": True,
            "harness_measured": False,
            "install_smoke_passed": 0,
            "install_smoke_total": FROZEN_INSTALL_SMOKE_TOTAL,
            "compat_matrix_passed": 0,
            "compat_matrix_total": FROZEN_COMPAT_MATRIX_TOTAL,
        }
        if (rejudge_only or resume) and install_ckpt.exists():
            if self._manifest is not None:  # R-05: never trust an unsigned / edited install checkpoint
                self._manifest.verify_file(install_ckpt)
            info = json.loads(install_ckpt.read_text(encoding="utf-8"))
            if "harness_measured" not in info:
                raise ManifestIntegrityError(f"{install_ckpt} lacks harness_measured; refusing to infer it")
            return info
        info: Dict[str, Any]
        # H-07: a self-reported matrix applies ONLY to the plugin it names (plugin_id [+ sha256]) and NEVER to
        # reference anchors / built-ins; its own measurement_mode string is never trusted.
        matrix_applies = False
        matrix_reject_reason = None
        signed_matrix = install_matrix_override is not None and "attestation" in install_matrix_override
        if signed_matrix:
            info = verified_install_matrix(
                install_matrix_override, self.install_trust, plugin_id=meta.plugin_id, build=plugin_build_sha256,
                artifact=plugin_artifact_sha256, num_runs=num_runs,
            )
            atomic_write_json(install_ckpt, info)
            if self._manifest is not None:
                self._manifest.record_file(install_ckpt)
            return info
        if install_matrix_override is not None and not signed_matrix:
            if is_reference:
                matrix_reject_reason = "reference_anchor_never_takes_external_matrix"
            elif install_matrix_override.get("plugin_id") != meta.plugin_id:
                matrix_reject_reason = f"matrix_plugin_id_mismatch:{install_matrix_override.get('plugin_id')!r}"
            elif install_matrix_override.get("plugin_sha256") and plugin_artifact_sha256 and \
                    install_matrix_override.get("plugin_sha256") != plugin_artifact_sha256:
                matrix_reject_reason = "matrix_plugin_sha256_mismatch"
            else:
                matrix_applies = True
        if matrix_applies:
            assert install_matrix_override is not None
            info = {
                "measurement_mode": "external_matrix_file",
                "claimed_measurement_mode": install_matrix_override.get("measurement_mode"),
                "self_reported": True,
                "harness_measured": False,
                "matrix_plugin_id": install_matrix_override.get("plugin_id"),
                "matrix_plugin_sha256": install_matrix_override.get("plugin_sha256"),
                "harness_plugin_artifact_sha256": plugin_artifact_sha256,
                "matrix_file_sha256": install_matrix_override.get("_file_sha256"),
                "install_smoke_passed": int(install_matrix_override.get("install_smoke_passed", 0)),
                "install_smoke_total": int(install_matrix_override.get("install_smoke_total", FROZEN_INSTALL_SMOKE_TOTAL)),
                "compat_matrix_passed": int(install_matrix_override.get("compat_matrix_passed", 0)),
                "compat_matrix_total": int(install_matrix_override.get("compat_matrix_total", FROZEN_COMPAT_MATRIX_TOTAL)),
            }
        elif real_install_smoke and adapter_import_path:
            # R-01: candidate (non-reference) plugin code runs the install smoke inside the same jail as the evaluation.
            is_sub = isinstance(adapter, SubprocessPluginAdapter)
            info = run_install_and_compat_suite(self.repo_root, adapter_import_path, smoke_trials=FROZEN_INSTALL_SMOKE_TOTAL,
                                                plugin_paths=plugin_paths, jailed=is_sub,
                                                launch_env=adapter.install_environment() if is_sub else None,
                                                prelaunch_checks=adapter.prelaunch_checks if is_sub else None,
                                                jail=("require" if is_sub and adapter.jailed else "off"))
            info["harness_measured"] = True
        elif real_install_smoke and isinstance(adapter, HTTPDSHPluginAdapter):
            info = run_http_install_and_compat_suite(adapter._base_url, meta.plugin_id, smoke_trials=FROZEN_INSTALL_SMOKE_TOTAL)
            # H-18 (not fully fixed): a protocol probe of an already-running server is not an install measurement.
            info["harness_measured"] = False
        else:
            if isinstance(adapter, HTTPDSHPluginAdapter) or adapter_import_path is not None:
                kind = "HTTP" if isinstance(adapter, HTTPDSHPluginAdapter) else "native"
                print(
                    f"[WARN] {kind} plugin '{meta.plugin_id}' skipped real install smoke and provided no --install-matrix; "
                    f"marking Dimension E as unmeasured (0/{FROZEN_INSTALL_SMOKE_TOTAL} install, 0/{FROZEN_COMPAT_MATRIX_TOTAL} compat)."
                )
            info = dict(unmeasured)
        if matrix_reject_reason:
            info["external_matrix_rejected"] = matrix_reject_reason
        atomic_write_json(install_ckpt, info)
        if self._manifest is not None:
            self._manifest.record_file(install_ckpt)
        return info

    def evaluate_plugin(
        self,
        adapter: MemoryPluginAdapter,
        u_ref: Optional[float],
        effect_floor: Optional[float],
        num_runs: int = 3,
        bootstrap_iterations: int = 10000,
        resume: bool = False,
        rejudge_only: bool = False,
        real_install_smoke: bool = False,
        adapter_import_path: Optional[str] = None,
        install_matrix_override: Optional[Dict[str, Any]] = None,
        suite_path: Optional[Path] = None,
        migration_suite_paths: Optional[Sequence[Path]] = None,
        audit_suite_path: Optional[Path] = None,
        declared_local_resources: Optional[Dict[str, Any]] = None,
        plugin_paths: Optional[List[str]] = None,
        plugin_artifact_sha256: Optional[str] = None,
        is_reference: Optional[bool] = None,
        derive_reference_anchor: bool = False,
    ) -> Dict[str, Any]:
        # H-02: candidate adapters never run on the harness thread.  Out-of-process plugins (subprocess / HTTP)
        # are used as-is; in-process ones are wrapped so their calls run on a separate worker thread.
        if type(num_runs) is not int or num_runs < 1 or type(bootstrap_iterations) is not int or bootstrap_iterations < 2:
            raise ValueError("Evaluation needs >=1 run and >=2 bootstrap samples")
        if resume and rejudge_only:
            raise ValueError("Choose resume or rejudge_only, not both")
        declared_local_resources = validate_declared_resources(declared_local_resources)
        if self.formal and isinstance(self.judge_engine, HTTPJudgeEngineAdapter):
            if not self.judge_engine.strict_parse or not self.judge_engine.judge_model_version:
                raise ValueError("Formal evaluation requires a pinned judge deployment revision and strict parsing")
        created_wrapper = False
        if isinstance(adapter, (SubprocessPluginAdapter, HTTPDSHPluginAdapter, ThreadIsolatedAdapter)):
            wrapped = adapter
        else:
            wrapped = ThreadIsolatedAdapter(adapter)
            created_wrapper = True
        inner = wrapped.inner if isinstance(wrapped, ThreadIsolatedAdapter) else wrapped
        if isinstance(wrapped, SubprocessPluginAdapter):
            isolation_mode = "subprocess"
        elif isinstance(wrapped, HTTPDSHPluginAdapter):
            isolation_mode = "http"
        else:
            isolation_mode = "in_process_thread"
        if is_reference is None:
            is_reference = type(inner).__module__ == "adapters.baselines"
        if isolation_mode == "in_process_thread" and is_reference:
            isolation_mode = "harness_builtin_reference"
        adapter = wrapped
        try:
            if self.formal and not is_reference and not (isinstance(adapter, SubprocessPluginAdapter) and adapter.private_network):
                raise ValueError("Formal candidates require verified prelaunch isolation")
            return self._evaluate_plugin_impl(
                adapter, u_ref, effect_floor, num_runs, bootstrap_iterations, resume, rejudge_only,
                real_install_smoke, adapter_import_path, install_matrix_override, suite_path,
                migration_suite_paths, audit_suite_path, declared_local_resources, plugin_paths,
                plugin_artifact_sha256, bool(is_reference), isolation_mode, derive_reference_anchor,
            )
        finally:
            if self.resource_monitor is not None:
                self.resource_monitor.abort_pending()
            if created_wrapper:
                wrapped.close()

    def _evaluate_plugin_impl(
        self,
        adapter: MemoryPluginAdapter,
        u_ref: Optional[float],
        effect_floor: Optional[float],
        num_runs: int,
        bootstrap_iterations: int,
        resume: bool,
        rejudge_only: bool,
        real_install_smoke: bool,
        adapter_import_path: Optional[str],
        install_matrix_override: Optional[Dict[str, Any]],
        suite_path: Optional[Path],
        migration_suite_paths: Optional[Sequence[Path]],
        audit_suite_path: Optional[Path],
        declared_local_resources: Optional[Dict[str, Any]],
        plugin_paths: Optional[List[str]],
        plugin_artifact_sha256: Optional[str],
        is_reference: bool,
        isolation_mode: str,
        derive_reference_anchor: bool,
    ) -> Dict[str, Any]:
        meta = adapter.metadata()  # H-31: frozen once per evaluation
        frozen_mapping = adapter.get_frozen_state_mapping()
        if hasattr(self.judge_engine, "reset_stats"):
            self.judge_engine.reset_stats()
        # v0.2.3 (S-12 integration): cross-subject audits judged 路径不明 across every run/suite of this plugin.
        self._path_unclear_count = 0
        main_suite_file = Path(suite_path) if suite_path is not None else (self.datasets_root / "dev" / "main_suite.json")
        main_suite = read_dataset(main_suite_file)
        audit_file = Path(audit_suite_path) if audit_suite_path is not None else (self.datasets_root / "audit" / "cross_subject_audit.json")
        audit_suite = read_dataset(audit_file)
        mig_files = [Path(p) for p in migration_suite_paths] if migration_suite_paths else sorted((self.datasets_root / "migrations").glob("unit_*.json"))
        mig_suites = [read_dataset(mf) for mf in mig_files]

        # H-06: E migration data provenance — sealed only if every unit is outside the public datasets/ tree AND
        # declares a sealed split.  Public dev units never feed a formal E.
        # R-08 (v0.2.3): a split string is no longer evidence.  Data is sealed only when its current bytes are
        # attested by the HMAC-signed sealed manifest (harness/integrity.py::verify_sealed_bundle).
        att = self.sealed_attestation
        has_sealed_migration_data = bool(mig_files) and all(
            (not self._is_public_dev_path(mf)) and attested_sealed(att, mf) for mf in mig_files
        )
        audit_sealed = (not self._is_public_dev_path(audit_file)) and attested_sealed(att, audit_file)
        main_sealed = (not self._is_public_dev_path(main_suite_file)) and attested_sealed(att, main_suite_file)

        suites = [main_suite, audit_suite, *mig_suites]
        suite_tags = [re.sub(r"[^\w.-]", "_", str(s["suite_id"])).casefold() for s in suites]
        if len(set(suite_tags)) != len(suites):
            raise ValueError("Duplicate suite file names in the frozen workload")
        for suite in suites:
            validate_replay_suite(suite)
        main_ids = {q["qid"] for q in main_suite["questions"]}
        if any(q["qid"] in main_ids for q in audit_suite["questions"]):
            raise ValueError("Main and audit questions must have distinct IDs for joint attribution")
        main_groups = {r["fact_group_id"] for r in main_suite["questions"] + main_suite.get("state_chains", [])}
        if any(q["fact_group_id"] in main_groups for q in audit_suite["questions"]):
            raise ValueError("Main and audit cannot share fact groups")
        cost_plan = {s["suite_id"]: [q["qid"] for q in s["questions"]] for s in suites}
        implementation = adapter.inner if isinstance(adapter, ThreadIsolatedAdapter) else adapter
        selector = adapter_import_path or getattr(adapter, "import_spec", None) or f"{type(implementation).__module__}:{type(implementation).__qualname__}"
        plugin_run_root = run_directory(self.runs_root, meta.plugin_id, isolation_mode == "harness_builtin_reference", selector)
        plugin_run_root.mkdir(parents=True, exist_ok=True)

        # R-01: runtime isolation attestation (canary probe inside the plugin's sandbox)
        gold_files = [main_suite_file, audit_file] + list(mig_files)
        forbidden = [self.repo_root, self.datasets_root, self.runs_root] + gold_files + secret_locations()
        if att and att.get("sealed_root"):
            forbidden.append(Path(att["sealed_root"]))
        isolation = self._isolation_attestation(adapter, isolation_mode, [Path(p).resolve() for p in forbidden],
                                                [Path(p).resolve() for p in gold_files])

        # R-05: signed run manifest binding (mode, data, prices) — resume/rejudge refuse on any mismatch
        judge_config = judge_configuration(self.repo_root, self.judge_engine)
        binding = {
            "harness_version": HARNESS_VERSION,
            "cost_question_plan": cost_plan,
            "run_plan": {"runs": num_runs, "bootstrap_iterations": bootstrap_iterations},
            "batch_id": self.judging_pass["batch_id"] if self.judging_pass else None,
            "reviewer_authority_sha256": digest({k: v.hex() for k, v in self.reviewer_keys.items()}),
            "plugin_build": {"source": build_digest(implementation, plugin_paths or getattr(adapter, "plugin_paths", []), self.runs_root),
                             "artifact": plugin_artifact_sha256, "selector": selector, "metadata": asdict(meta),
                             "launch_config_hash": digest(getattr(adapter, "_extra_env", {})),
                             "http_endpoint": digest(getattr(implementation, "_base_url", None)),
                             "protocol": digest({p.relative_to(self.repo_root).as_posix(): sha256_path(p)
                                                 for p in sorted((self.repo_root / "adapters").rglob("*.py"))})},
            "frozen_state_mapping": frozen_mapping,
            "declared_local_resources": declared_local_resources,
            "resource_monitor_sha256": self.resource_monitor.sha256 if self.resource_monitor is not None else None,
            "reader": {"tap_sha256": sha256_path(self.repo_root / "harness/context_tap.py"), "engine": type(self.judge_engine).__qualname__, "model": getattr(self.judge_engine, "answer_model", None),
                       "version": getattr(self.judge_engine, "answer_model_version", None),
                       "implementation": method_digest(self.judge_engine.generate_answer),
                       "fact_parser": sha256_path(self.repo_root / "adapters/text_facts.py"),
                       "temperature": getattr(getattr(self.judge_engine, "client", None), "temperature", None),
                       "max_output_tokens": getattr(self.judge_engine, "answer_max_output_tokens", None),
                       "thinking_enabled": getattr(self.judge_engine, "answer_thinking_enabled", None),
                       "endpoint": digest(getattr(self.judge_engine, "proxy_base_url", None)),
                       "templates": digest([ANSWER_SYSTEM, ANSWER_USER_TEMPLATE]), "window": 4, "tokenizer": TOKENIZER_ID},
            "profile": self.config_profile,
            "install_configuration": {"enabled": real_install_smoke, "matrix": digest(install_matrix_override),
                                      "trusted_runner_keys": sorted(self.install_trust)},
            "plugin_upstream": digest([self.metering_upstream_url, self.upstream_models]),
            "private_network_required": bool(getattr(adapter, "private_network", False)),
            "isolation_mode": isolation_mode,
            "formal": bool(self.formal),
            "budget_tokens": int(self.budget_tokens),
            "price_table_sha256": sha256_path(self.price_table_path),
            "model_profile": dict(sorted(self.model_profile.items())),
            "main_suite_sha256": sha256_path(main_suite_file),
            "audit_suite_sha256": sha256_path(audit_file),
            "migration_suite_sha256": [sha256_path(mf) for mf in mig_files],
        }
        if resume and not rejudge_only and self.judging_pass and not any(plugin_run_root.iterdir()):
            resume = False  # an interrupted formal batch can contain candidates that never started
        if resume or rejudge_only:
            if isinstance(adapter, HTTPDSHPluginAdapter) and not plugin_artifact_sha256 and meta.commit_hash in ("", "unpinned", "不适用"):
                raise ManifestIntegrityError("HTTP checkpoint reuse requires a pinned build digest or commit")
            self._manifest = RunManifest.load(plugin_run_root, meta.plugin_id)
            self._manifest.check_binding(binding)
        else:
            if any(plugin_run_root.iterdir()):
                raise ManifestIntegrityError(f"Existing results in {plugin_run_root}. Use --resume or a fresh --runs-dir")
            self._manifest = RunManifest(plugin_run_root, meta.plugin_id, binding)
            self._manifest.save()
        judging_pass = self.judging_pass
        if self.formal and judging_pass is None:
            judging_pass = prepare_judging_pass(
                plugin_run_root, judge_config, binding, resume=resume, rejudge_only=rejudge_only,
                manifest=self._manifest,
            )

        if self.formal and not isolation.get("verified"):
            raise ValueError("Formal isolation attestation failed")
        e_env_info = self._resolve_install_matrix(
            adapter, meta, plugin_run_root, is_reference, resume, rejudge_only, real_install_smoke,
            adapter_import_path, install_matrix_override, plugin_paths, plugin_artifact_sha256,
            binding["plugin_build"]["source"], num_runs,
        )
        e_self_reported = bool(e_env_info.get("self_reported"))
        e_harness_measured = bool(e_env_info.get("harness_measured"))
        e_operator_verified = e_env_info.get("operator_verified") is True

        u_ref_ok = is_finite_number(u_ref) and u_ref > 0
        u_ref_eff = u_ref if u_ref_ok else None

        # Embedded metering proxy: the plugin's own LLM/embedding calls are booked per run via bearer token.
        proxy: Optional[LocalMeteringHTTPProxy] = None
        if not rejudge_only:
            proxy = LocalMeteringHTTPProxy(
                MeteringLedger(self.price_table_path), upstream_base_url=self.metering_upstream_url,
                upstream_api_key=self.metering_upstream_key, require_token=True, model_profile=self.model_profile,
                upstream_models=self.upstream_models,
            )
            proxy_url = proxy.start(adapter.metering_socket() if isinstance(adapter, SubprocessPluginAdapter) else None)

        run_summaries: List[RunSummary] = []
        diagnostics = Diagnostics()
        per_run_chains: List[List[StateChainRecord]] = []
        per_run_rets: List[List[RetrievalSample]] = []
        per_run_ans: List[List[AnswerSample]] = []
        per_run_mig_ans = []
        comparison_counts = {}
        per_run_costs: List[Dict[str, Any]] = []
        per_run_cost_status: List[Dict[str, Any]] = []
        per_run_generalization: List[GeneralizationRecord] = []
        all_review_records: List[Dict[str, Any]] = []
        mig_ids = [ms["suite_id"] for ms in mig_suites]
        e_score_reason: Optional[str] = None

        try:
            for r_idx in range(1, num_runs + 1):
                run_id = f"run_{r_idx}"
                ckpt_dir = plugin_run_root / run_id
                ckpt_dir.mkdir(parents=True, exist_ok=True)
                cost_ckpt = ckpt_dir / "05_cost_ledger.json"
                ledger_path = ckpt_dir / "05_metering_ledger.jsonl"
                cost_ctx: Dict[str, Any] = {
                    "declared_local_resources": declared_local_resources, "is_reference": is_reference,
                    "plugin_build": digest(binding["plugin_build"]), "problems": [],
                }
                ledger_problem: Optional[str] = None
                ledger_key = (derive_key("formal-ledger", judging_pass["batch_id"], meta.plugin_id, run_id)
                              if judging_pass else derive_key("ledger", meta.plugin_id, run_id))
                if (resume or rejudge_only) and ledger_path.exists():
                    try:
                        ledger = MeteringLedger.from_file(self.price_table_path, ledger_path, mac_key=ledger_key)
                        ledger_problem = self._ledger_matches_manifest(ledger)
                    except LedgerUnreadableError as exc:
                        ledger_problem = f"ledger_unreadable:{exc}"
                    if ledger_problem:
                        # never append to / rewrite a ledger that failed verification
                        ledger = MeteringLedger(self.price_table_path, ledger_path=None, mac_key=ledger_key)
                else:
                    # A missing ledger on resume/rejudge is caught per reused suite (cost_rows_missing_for_reused_suite);
                    # suites that are re-executed now write fresh rows.
                    if not (resume or rejudge_only) and ledger_path.exists():
                        ledger_path.unlink()
                    ledger = MeteringLedger(self.price_table_path, ledger_path=ledger_path, mac_key=ledger_key)
                    if self.formal and not self._manifest.digest_of(ledger_path):
                        self._record_ledger_head(ledger)
                if proxy is not None and not rejudge_only:
                    tok = proxy.issue_token(run_id, stage="init", ledger=ledger)
                    cost_ctx.update({"proxy": proxy, "token": tok})
                    cost_ctx["proxy_url"] = proxy_url

                kw = dict(resume=resume, rejudge_only=rejudge_only, meta=meta, cost_ctx=cost_ctx,
                          frozen_mapping=frozen_mapping, judging_pass=judging_pass)
                chains, ret_samples, ans_samples, rev_main, sev_main, cont_main = self._run_or_load_suite_artifacts(
                    adapter, main_suite, run_id, ledger, ckpt_dir, **kw)
                audit_chains, audit_ret, audit_ans, rev_audit, sev_audit, cont_audit = self._run_or_load_suite_artifacts(
                    adapter, audit_suite, run_id, ledger, ckpt_dir, **kw)

                diagnostics.observe(run_id, "main", chains, ret_samples, ans_samples, frozen_mapping)
                diagnostics.observe(run_id, "audit", audit_chains, audit_ret, audit_ans, frozen_mapping)
                combined_ans = ans_samples + audit_ans
                all_review_records.extend(rev_main + rev_audit)

                res_a = compute_score_a(chains, frozen_mapping, has_state_snapshot_access=meta.supports_state_snapshot)
                res_b = compute_score_b(ret_samples, has_context_log_access=meta.supports_context_tap)
                res_c = compute_score_c(combined_ans)

                mig_results: List[MigrationUnitResult] = []
                mig_c_results: List[Any] = []
                mig_ans_all = {}
                for unit_index, m_data in enumerate(mig_suites, 1):
                    m_chains, m_ret, m_ans, m_review, m_severe, m_contamination = self._run_or_load_suite_artifacts(
                        adapter, m_data, run_id, ledger, ckpt_dir, **kw)
                    diagnostics.observe(run_id, f"migration_{unit_index}", m_chains, m_ret, m_ans, frozen_mapping)
                    all_review_records.extend(m_review)
                    sev_main |= m_severe
                    cont_main |= m_contamination
                    m_c = compute_score_c(m_ans)
                    mig_c_results.append(m_c)
                    mig_ans_all[m_data['suite_id']] = m_ans
                    mig_results.append(MigrationUnitResult(m_data["suite_id"], m_c.planned_count, m_c.strict_pass_count))

                env_counts = e_env_info["per_run"][run_id] if e_operator_verified else e_env_info
                gen_rec = GeneralizationRecord(
                    migration_units=mig_results,
                    install_smoke_passed=int(env_counts["install_smoke_passed"]),
                    install_smoke_total=int(env_counts["install_smoke_total"]),
                    compat_matrix_passed=int(env_counts["compat_matrix_passed"]),
                    compat_matrix_total=int(env_counts["compat_matrix_total"]),
                    has_sealed_migration_data=has_sealed_migration_data,
                )
                if e_env_info.get("unmeasured", False):
                    e_score_val, e_score_reason = None, "install_matrix_unmeasured"
                elif self.formal and not has_sealed_migration_data:
                    e_score_val, e_score_reason = None, "formal_E_requires_sealed_migration_units"
                elif self.formal and not e_operator_verified:
                    e_score_val, e_score_reason = None, "formal_E_requires_verified_target_environments"
                else:
                    # Smoke (non-formal) preview on public dev units is allowed but labelled public_dev.
                    e_score_val = compute_score_e(replace(gen_rec, has_sealed_migration_data=True)).score
                per_run_generalization.append(gen_rec)

                # H-03/H-05: D cost comes ONLY from the persisted ledger; verifiability is computed.
                cost_problems: List[str] = list(cost_ctx.get("problems", []))
                if ledger_problem:
                    cost_problems.append(ledger_problem)
                cost_summary: Optional[Dict[str, Any]] = None
                try:
                    if ledger_problem:
                        raise LedgerUnreadableError(ledger_problem)
                    disk_ledger = MeteringLedger.from_file(self.price_table_path, ledger_path, mac_key=ledger_key)
                    mm = self._ledger_matches_manifest(disk_ledger)
                    if mm:
                        raise LedgerUnreadableError(mm)
                    # R-02: the harness's in-memory ledger is authoritative; the disk copy must agree with it.
                    _dsum, _msum = disk_ledger.summarize_run(run_id), ledger.summarize_run(run_id)
                    if _dsum != _msum or disk_ledger.completed_suites(run_id) != ledger.completed_suites(run_id):
                        _diff = sorted(k for k in set(_dsum) | set(_msum) if _dsum.get(k) != _msum.get(k))
                        raise LedgerUnreadableError("ledger_disk_differs_from_harness_memory:" + ",".join(_diff))
                    if disk_ledger.unverifiable_for(run_id):
                        cost_problems.append(f"metering_unverifiable_calls:{len(disk_ledger.unverifiable_for(run_id))}")
                    completed = disk_ledger.completed_suites(run_id)
                    for sid in [main_suite["suite_id"], audit_suite["suite_id"]] + mig_ids:
                        if sid not in completed:
                            cost_problems.append(f"suite_cost_rows_missing:{sid}")
                        elif completed[sid] in ("harness_measured_cpu+declared", "plugin_declared"):
                            cost_problems.append(f"local_resources_self_declared:{sid}")
                        elif not (completed[sid] == "operator_resource_monitor" if self.resource_monitor is not None
                                  else not self.formal and is_reference and completed[sid] == "harness_measured_cpu"):
                            cost_problems.append(f"local_resources_{completed[sid]}:{sid}")
                    cost_summary = disk_ledger.summarize_run(run_id)
                except LedgerUnreadableError as exc:
                    cost_problems.append(f"ledger_unreadable:{exc}")
                if not u_ref_ok and not derive_reference_anchor:
                    cost_problems.append("u_ref_unavailable")
                cost_problems = sorted(set(cost_problems))
                if ledger_path.exists() and not ledger_problem:
                    self._record_ledger_head(ledger)
                cost_verifiable = cost_summary is not None and not cost_problems
                reconciled_path = ckpt_dir / "05_api_billing_receipt.json"
                receipt = self.billing_receipts.get((meta.plugin_id, run_id))
                if self._manifest.digest_of(reconciled_path):
                    self._manifest.verify_file(reconciled_path)
                    if receipt is None:
                        receipt = json.loads(reconciled_path.read_text(encoding="utf-8"))
                if receipt is not None:
                    if cost_summary is None:
                        raise ValueError(f"Cannot reconcile billing for {meta.plugin_id}/{run_id} without its verified ledger")
                    cost_summary = summarize_receipt(receipt, disk_ledger, run_id=run_id,
                                                     ledger_commitment=self._manifest.digest_of(ledger_path))
                    atomic_write_json(reconciled_path, receipt)
                    self._manifest.record_file(reconciled_path)
                status_row = {"run_id": run_id, "cost_verifiable": cost_verifiable, "problems": cost_problems,
                              "ledger_file": ledger_path.name,
                              "ledger_commitment": self._manifest.digest_of(ledger_path) if not ledger_problem else None,
                              "disclosed_converted_cost_cny": (cost_summary or {}).get("converted_total_cost_cny"),
                              "billing": (cost_summary or {}).get("billing"),
                              "network_scope": ("private_loopback_with_metering_socket" if isolation.get("checks", {}).get("network_namespace", {}).get("blocked")
                                                else "builtin_reference" if is_reference else "egress_unverified")}
                atomic_write_json(cost_ckpt, {"derived_from": ledger_path.name, "verifiability": status_row,
                                              "summary": cost_summary})
                self._manifest.record_file(cost_ckpt)

                per_run_chains.append(chains)
                per_run_rets.append(ret_samples)
                per_run_ans.append(combined_ans)
                for suite, samples in ((main_suite, ans_samples), (audit_suite, audit_ans)):
                    by_qid = {a.qid: a for a in samples}
                    for question in suite["questions"]:
                        counts = comparison_counts.setdefault(question["stratum_id"], {}).setdefault(
                            question["fact_group_id"], [0, 0, 0])
                        counts[1] += 1
                        if question["qid"] in by_qid:
                            verdict = evaluate_valid_and_strict_pass(by_qid[question["qid"]])
                            counts[0] += int(verdict.is_strict_pass)
                            counts[2] += int(verdict.is_valid_response)
                per_run_mig_ans.append(mig_ans_all)
                per_run_costs.append(cost_summary or {"converted_total_cost_cny": None, "variable_cost_by_group": {}})
                per_run_cost_status.append(status_row)

                workload_results = [res_c, *mig_c_results]
                planned = sum(c.planned_count for c in workload_results)
                valid = sum(c.valid_response_count for c in workload_results)
                severe_fabrication = any(a.severe_fabrication_confirmed
                                         for answers in (combined_ans, *mig_ans_all.values()) for a in answers)
                per_stratum_counts: Dict[str, List[int]] = {}
                for a_item in ans_samples:
                    st_counts = per_stratum_counts.setdefault(a_item.stratum_id, [0, 0])
                    if a_item.is_planned:
                        st_counts[1] += 1
                        if evaluate_valid_and_strict_pass(a_item).is_valid_response:
                            st_counts[0] += 1
                key_stratum_cov = {
                    st: (v_cnt / p_cnt if p_cnt > 0 else 0.0)
                    for st, (v_cnt, p_cnt) in sorted(per_stratum_counts.items())
                }
                run_summaries.append(
                    RunSummary(
                        run_id=run_id,
                        score_a=res_a.score,
                        score_b=res_b.score,
                        score_c=res_c.score,
                        score_e=e_score_val,
                        c_grounded=res_c.grounded_answering,
                        c_uncertainty=res_c.uncertainty_retention,
                        c_boundary=res_c.boundary_restraint,
                        converted_cost=(cost_summary["converted_total_cost_cny"] if cost_verifiable and cost_summary else None),
                        actual_billed_cost=(cost_summary or {}).get("actual_billed_cost_cny"),
                        cost_verifiable=cost_verifiable,
                        strict_pass_count=sum(c.strict_pass_count for c in workload_results),
                        planned_count=planned,
                        valid_response_count=valid,
                        confirmed_fabrication_count=sum(c.confirmed_fabrication_count for c in workload_results),
                        overall_coverage_rate=valid / planned if planned else 0.0,
                        key_stratum_coverage_rates=key_stratum_cov,
                        severe_event_confirmed=(sev_main or sev_audit or severe_fabrication),
                        contamination_confirmed=(cont_main or cont_audit),
                        **audit_fields_from_results(res_a, res_c, *mig_c_results),
                    )
                )
                if proxy is not None and cost_ctx.get("token"):
                    proxy.revoke_token(cost_ctx["token"])
        finally:
            if proxy is not None:
                proxy.stop()

        all_cost_verifiable = all(r.cost_verifiable for r in run_summaries)

        if derive_reference_anchor:
            h = sum(r.strict_pass_count for r in run_summaries)
            n = sum(r.planned_count for r in run_summaries)
            k = sum((ExactScore(r.converted_cost) for r in run_summaries if r.converted_cost is not None), ExactScore(0))
            complete_reference = not any(
                r.infra_failure_count or r.contamination_confirmed for r in run_summaries
            )
            u_ref = k / h if h and all_cost_verifiable and k > 0 and complete_reference else None
            u_ref_ok = u_ref is not None
            u_ref_eff = u_ref if u_ref_ok else None
            effect_floor = ExactScore(Fraction(h, n)) if n and complete_reference else None

        # Export human review queue (§3)
        review_queue = build_human_review_queue(
            all_review_records, normal_sample_rate=0.10, freeze_sample_slots=self.formal,
        )
        pending_human_review = 0
        if self.formal:
            receipts_path = plugin_run_root / "evaluated_reviews" / f"{judging_pass['pass_id']}.json"
            signoffs = dict(self.review_signoffs)
            if self._manifest.digest_of(receipts_path):
                self._manifest.verify_file(receipts_path)
                for receipt in json.loads(receipts_path.read_text(encoding="utf-8")):
                    signoffs.setdefault(digest(receipt["challenge"]), receipt)
            receipts = check_review_queue(
                review_queue, plugin_id=meta.plugin_id, batch_id=judging_pass["batch_id"],
                reviewer_keys=self.reviewer_keys, signoffs=signoffs,
            )
            pending_human_review = len(review_queue) - len(receipts)
            atomic_write_json(receipts_path, receipts)
            self._manifest.record_file(receipts_path)
        review_path = plugin_run_root / "human_review_queue.jsonl"
        atomic_write_jsonl(review_path, [asdict(item) for item in review_queue])
        self._manifest.record_file(review_path)

        # R-15: the pre-registered minimum run count is frozen, never the CLI's --runs.
        agg = aggregate_multi_run(run_summaries, u_ref=u_ref_eff, effect_floor=effect_floor, required_min_runs=FROZEN_MIN_RUNS)

        # §3.3 Full-metric SHA-256 Stratified Cluster Bootstrap (fixed cost once per run, variable cost by fact group)
        # v0.2.3 (N-15/S-22 integration): strata/groups come from the FROZEN package (questions + state chains of
        # the main and audit suites), not from whichever answer rows exist.
        strata_groups: Dict[str, List[str]] = planned_strata_groups(main_suite, audit_suite)

        def _index_by_sg(items: Sequence[Any]) -> Dict[Tuple[str, str], List[Any]]:
            idx: Dict[Tuple[str, str], List[Any]] = {}
            for it in items:
                idx.setdefault((it.stratum_id, it.fact_group_id), []).append(it)
            return idx

        run_chain_idx = [_index_by_sg(cs) for cs in per_run_chains]
        run_ret_idx = [_index_by_sg(rs) for rs in per_run_rets]
        run_ans_idx = [_index_by_sg(ans) for ans in per_run_ans]

        # Migration units are separate sampling populations even if their native stratum IDs coincide.
        mig_strata = {}
        for suite in mig_suites:
            for sid, groups in planned_strata_groups(suite).items():
                key = "migration:" + json.dumps([suite["suite_id"], sid], ensure_ascii=False)
                if key in strata_groups:
                    raise ValueError("Duplicate sampling stratum")
                strata_groups[key] = groups
                mig_strata[key] = (suite["suite_id"], sid)
        migration_counts = []
        for by_suite in per_run_mig_ans:
            counts = {}
            for sid, (unit, native_sid) in mig_strata.items():
                for a in by_suite[unit]:
                    if a.stratum_id == native_sid and a.is_planned and a.failure_type != FailureType.INFRA_FAILURE:
                        verdict = evaluate_valid_and_strict_pass(a)
                        row = counts.setdefault((sid, a.fact_group_id), [0, 0, 0, 0])
                        row[0] += int(verdict.is_strict_pass)
                        row[1] += 1
                        row[2] += int(verdict.is_valid_response)
                        row[3] += int(verdict.is_valid_response and a.confirmed_fabrication)
            migration_counts.append(counts)

        group_costs = []
        for cost in per_run_costs:
            rates = {}
            for suite in suites:
                native = planned_strata_groups(suite)
                for sid, gids in native.items():
                    stratum = next((k for k, v in mig_strata.items() if v == (suite["suite_id"], sid)), sid)
                    for gid in gids:
                        key = (stratum, gid)
                        unit_costs = cost.get("variable_cost_by_suite_group", {}).get(suite["suite_id"], {})
                        rates[key] = rates.get(key, 0) + unit_costs.get(gid, 0)
            group_costs.append(rates)

        def _clone_ans(a: AnswerSample, inst_id: str) -> AnswerSample:
            return replace(a, fact_group_id=inst_id)

        def _all_metrics(payload: Dict[str, List[Tuple[str, str]]]) -> Dict[str, Optional[float]]:
            a_vals: List[Optional[float]] = []
            b_vals: List[Optional[float]] = []
            c_vals: Dict[str, List[Optional[float]]] = {"C": [], "C_grounded": [], "C_uncertainty": [], "C_boundary": []}
            e_vals = []
            total_k = 0.0
            total_h = total_n = total_fab = total_valid = 0
            for r_i in range(num_runs):
                if meta.supports_state_snapshot and frozen_mapping is not None:
                    samp_chains = [
                        StateChainRecord(ch.chain_id, inst_id, sid, ch.checkpoints, ch.has_spurious_state)
                        for sid, pairs in payload.items() for orig_gid, inst_id in pairs
                        for ch in run_chain_idx[r_i].get((sid, orig_gid), [])
                    ]
                    a_vals.append(compute_score_a(samp_chains, frozen_mapping, has_state_snapshot_access=True).score)
                else:
                    a_vals.append(None)
                if meta.supports_context_tap:
                    samp_rets = [
                        replace(rs, fact_group_id=inst_id)
                        for sid, pairs in payload.items() for orig_gid, inst_id in pairs
                        for rs in run_ret_idx[r_i].get((sid, orig_gid), [])
                    ]
                    b_vals.append(compute_score_b(samp_rets, has_context_log_access=True).score)
                else:
                    b_vals.append(None)
                cost = per_run_costs[r_i]
                var_map = group_costs[r_i]
                run_k: Optional[float] = None
                if cost.get("converted_total_cost_cny") is not None:
                    resampled_var_base = sum(var_map.values())
                    run_k = max(0.0, cost["converted_total_cost_cny"] - resampled_var_base)
                samp_ans: List[AnswerSample] = []
                unit_counts = {unit: [0, 0] for unit in mig_ids}
                for sid, pairs in payload.items():
                    for orig_gid, inst_id in pairs:
                        if run_k is not None:
                            run_k += var_map.get((sid, orig_gid), 0.0)
                        if sid in mig_strata:
                            h, n, valid, fabricated = migration_counts[r_i].get((sid, orig_gid), (0, 0, 0, 0))
                            counts = unit_counts[mig_strata[sid][0]]
                            counts[0] += h
                            counts[1] += n
                            total_valid += valid
                            total_fab += fabricated
                            continue
                        samp_ans.extend(_clone_ans(a, inst_id) for a in run_ans_idx[r_i].get((sid, orig_gid), []))
                rc = compute_score_c(samp_ans)
                total_k += run_k or 0.0
                total_h += rc.strict_pass_count + sum(h for h, n in unit_counts.values())
                total_n += rc.planned_count + sum(n for h, n in unit_counts.values())
                if agg.score_e is not None:
                    units = [MigrationUnitResult(unit, n, h) for unit, (h, n) in unit_counts.items()]
                    e_vals.append(compute_score_e(replace(per_run_generalization[r_i], migration_units=units, has_sealed_migration_data=True)).score)
                total_fab += rc.confirmed_fabrication_count
                total_valid += rc.valid_response_count
                c_vals["C"].append(rc.score)
                c_vals["C_grounded"].append(rc.grounded_answering)
                c_vals["C_uncertainty"].append(rc.uncertainty_retention)
                c_vals["C_boundary"].append(rc.boundary_restraint)

            def _mean(vs: List[Optional[float]]) -> Optional[float]:
                return None if (not vs or any(v is None for v in vs)) else sum(vs) / len(vs)  # type: ignore[arg-type]

            out: Dict[str, Optional[float]] = {"A": _mean(a_vals), "B": _mean(b_vals)}
            for k_, vs in c_vals.items():
                out[k_] = _mean(vs)
            out["hallucination_rate"] = (total_fab / total_valid) if total_valid > 0 else None
            if all_cost_verifiable and u_ref_ok and not agg.infra_failure_count:
                _d_res = compute_score_d(total_k, total_h, total_n, u_ref_eff, effect_floor)
                out["D"] = _d_res.score if _d_res.status == "ok" else None
            else:
                out["D"] = None
            out["E"] = _mean(e_vals)
            out["Total"] = compute_total_score(out["A"], out["B"], out["C"], out["D"], out["E"]) if agg.total_score is not None else None
            return out

        bootstrap_cis: Dict[str, Dict[str, Any]] = {}
        estimates = stratified_cluster_bootstrap(
            strata_groups, _all_metrics, iterations=bootstrap_iterations,
            metric_names=("A", "B", "C", "C_grounded", "C_uncertainty", "C_boundary", "hallucination_rate", "D", "E", "Total"),
        )
        for m_name, b_res in estimates.items():
            bootstrap_cis[m_name] = {
                "point": b_res.point_estimate, "ci_low": b_res.ci_low, "ci_high": b_res.ci_high,
                "status": b_res.status, "valid_resamples": b_res.valid_resamples,
            }

        # The original pooled estimator is authoritative, not a reorder of sampled cost terms.
        for name, point in {"A": agg.score_a, "B": agg.score_b, "C": agg.score_c,
                            "C_grounded": agg.c_grounded, "C_uncertainty": agg.c_uncertainty,
                            "C_boundary": agg.c_boundary, "hallucination_rate": agg.hallucination_rate,
                            "D": agg.score_d_detail.score, "E": agg.score_e, "Total": agg.total_score}.items():
            bootstrap_cis[name]["point"] = point
            if point is None:
                bootstrap_cis[name].update(ci_low=None, ci_high=None, status="不可判")

        # R-15: the Total CI uses the same gate as its point estimate (point 不计算 => CI 不可判).
        if agg.total_score is None:
            bootstrap_cis["Total"] = {"point": None, "ci_low": None, "ci_high": None, "status": "不可判",
                                      "valid_resamples": 0, "reason": "point_estimate_not_computed"}

        # Pre-registered qualification metrics -> eligibility keys (uncomputable => None == 不可判)
        elig_key = {"Total": "total", "A": "A", "B": "B", "C": "C", "E": "E", "C_grounded": "C_grounded",
                    "C_uncertainty": "C_uncertainty", "C_boundary": "C_boundary", "hallucination_rate": "hallucination_rate"}
        qual_cis_for_elig: Dict[str, Optional[Tuple[float, float]]] = {}
        for m_name, e_key in elig_key.items():
            ci = bootstrap_cis.get(m_name, {})
            qual_cis_for_elig[e_key] = (
                (ci["ci_low"], ci["ci_high"])
                if ci.get("status") == "ok" and ci.get("ci_low") is not None and ci.get("ci_high") is not None
                else None
            )

        main_strata_groups: Dict[str, set] = {}
        for qd in main_suite.get("questions", []):
            main_strata_groups.setdefault(qd["stratum_id"], set()).add(qd["fact_group_id"])
        min_groups_ok = bool(main_strata_groups) and all(len(gset) >= 20 for gset in main_strata_groups.values())
        any_severe_fab = any(rec['sample'].severe_fabrication_confirmed for rec in all_review_records)

        # v0.2.3 (N-12 integration): judge parse failures enter the state machine (③ 暂待复核（判分争议）) instead
        # of a post-hoc status rewrite.  The offline heuristic judge parses no model output -> 0 by construction.
        judge_stats = dict(getattr(self.judge_engine, "stats", {}))
        judge_parse_failures = int(judge_stats.get("parse_failures", 0))

        elig = determine_eligibility(
            EligibilityInput(
                has_state_snapshot_access=meta.supports_state_snapshot,
                has_context_log_access=meta.supports_context_tap,
                contamination_or_tampering_confirmed=agg.any_contamination,
                severe_fabrication_confirmed=any_severe_fab,
                severe_boundary_violation_confirmed=any(rec["sample"].severe_boundary_violation_confirmed
                                                       for rec in all_review_records),
                score_a=agg.score_a,
                score_b=agg.score_b,
                score_c=agg.score_c,
                score_d=agg.score_d_detail.score,
                score_e=agg.score_e,
                total_score=agg.total_score,
                d_enabled=(agg.score_d_detail.status == "ok"),
                c_grounded=agg.c_grounded,
                c_uncertainty=agg.c_uncertainty,
                c_boundary=agg.c_boundary,
                hallucination_rate=agg.hallucination_rate,
                coverage_passed=agg.all_runs_coverage_passed,
                min_fact_groups_passed=min_groups_ok,
                required_runs_complete=agg.required_runs_complete,
                qualification_cis=qual_cis_for_elig,
                a_audit_missing_checkpoints=agg.a_audit_missing_checkpoints,
                c_audit_missing_answers=agg.c_audit_missing_answers,
                infra_failure_count=agg.infra_failure_count,
                judge_parse_failures=judge_parse_failures,
                cross_entity_path_unclear=int(getattr(self, "_path_unclear_count", 0)),
                dispute_or_suspected_major_error_pending=bool(pending_human_review),
            )
        )

        def _bar_recommend(reason: str) -> None:
            elig.can_recommend = False
            if elig.primary_status == QualificationStatus.RECOMMENDABLE:
                elig.primary_status = QualificationStatus.DISPLAY_ONLY
            elig.trigger_reasons.append(reason)

        if e_self_reported:
            _bar_recommend("e_install_matrix_self_reported (H-07: self-reported matrices never qualify for 可推荐)")
        if not isolation.get("verified"):
            # R-01/R-10 (DEVIATIONS.md): without attested isolation the plugin could have read gold, so its quality
            # readings are not admissible for recommendation.  Closest rubric rule: §3.4 ④ 展示成绩 (missing a
            # precondition) — readings kept, never 可推荐; formal refuses.
            _bar_recommend("isolation_unverified:" + ";".join(isolation.get("reasons", []))[:300])
        if not all_cost_verifiable:
            elig.trigger_reasons.append("cost_unverifiable:" + ";".join(sorted({p for r in per_run_cost_status for p in r["problems"]})))
        if e_score_reason and agg.score_e is None:
            elig.trigger_reasons.append(f"E_未测:{e_score_reason}")

        # H-02/H-23: formal-eligibility marker; nothing produced outside a formal run may be read as formal.
        formal_reasons: List[str] = []
        if agg.infra_failure_count:
            formal_reasons.append("infrastructure_failure_rerun_required")
        if not self.formal:
            formal_reasons.append("non_formal_smoke_mode")
        if self._is_public_dev_path(main_suite_file):
            formal_reasons.append("public_dev_main_suite")
        if isolation_mode == "in_process_thread":
            formal_reasons.append("in_process_adapter (formal runs accept only subprocess/HTTP plugins)")
        if not isolation.get("verified"):
            formal_reasons.append("isolation_unverified")
        if not main_sealed:
            formal_reasons.append("main_suite_not_attested_sealed")
        # v0.2.3 (N-4 integration): the main suite's own sealed flag / split / content commitment and the signed
        # sealed_manifest.json next to it (scoring/sealed_manifest.py is the single manifest verifier).
        if self.formal:
            from harness.dataset_audit import audit_dataset_file
            if not audit_dataset_file(main_suite_file).formal_independence_ready:
                formal_reasons.append("main_dataset_independence_unverified")
                _bar_recommend("main_dataset_independence_unverified")
            for r_ in check_formal_main_suite(main_suite, main_suite_file):
                if r_ not in formal_reasons:
                    formal_reasons.append(r_)
        if not has_sealed_migration_data:
            formal_reasons.append("public_dev_migration_units (E 未测 on formal board)")
        if not audit_sealed:
            formal_reasons.append("public_dev_audit_suite")
        if e_self_reported:
            formal_reasons.append("self_reported_install_matrix")
        if self.formal and meta.supports_state_snapshot and meta.supports_context_tap and not e_operator_verified:
            formal_reasons.append("target_environment_matrix_unverified")
        if pending_human_review:
            formal_reasons.append("human_review_pending")
        if elig.primary_status == QualificationStatus.INVALID_RUN:
            formal_reasons.append("invalid_run")
        if not all_cost_verifiable:
            formal_reasons.append("cost_unverifiable")
        if not hasattr(self.judge_engine, "client"):
            formal_reasons.append("offline_heuristic_judge (plumbing only)")
        if num_runs < FROZEN_MIN_RUNS:
            formal_reasons.append(f"runs<{FROZEN_MIN_RUNS}")
        if bootstrap_iterations < FROZEN_BOOTSTRAP_ITERATIONS:
            formal_reasons.append(f"bootstrap_iterations<{FROZEN_BOOTSTRAP_ITERATIONS}")
        elif self.formal and bootstrap_iterations != FROZEN_BOOTSTRAP_ITERATIONS:
            formal_reasons.append("bootstrap_iterations_not_frozen")
        formal_reasons.extend(self.extra_formal_ineligibility)

        pair_info, originals, rewrites = paired_retrieval_rates(main_suite, per_run_rets)

        return {
            "plugin": asdict(meta),
            "result_directory": plugin_run_root.name,
            "build_sha256": binding["plugin_build"]["source"],
            "build_configuration_sha256": digest(binding["plugin_build"]),
            "comparison_identity": comparison_identity(binding, judge_config, e_env_info, ledger.price_table),
            "isolation_mode": isolation_mode,
            "isolation_attestation": isolation,
            "harness_version": HARNESS_VERSION,
            "formal_eligible": not formal_reasons,
            "formal_ineligible_reasons": formal_reasons,
            "judge_stats": judge_stats,
            "execution_failures": {kind.value: dict(Counter(rec["failure"]["failure_stage"] for rec in all_review_records
                                   if rec.get("failure") and rec["failure"]["failure_type"] == kind.value))
                                   for kind in (FailureType.INFRA_FAILURE, FailureType.SYSTEM_EXEC_FAILURE)},
            "state_mapping_sha256": adapter.state_mapping_sha256(),
            "tokenizer_id": TOKENIZER_ID,
            "judge_prompts_sha256": {
                "step1": judge_prompt_sha256(STEP1_CLAIM_JUDGE_PROMPT),
                "step2": judge_prompt_sha256(STEP2_FABRICATION_REVIEW_PROMPT),
                "full_templates": compute_full_templates_sha256(),
            },
            "report_type": elig.report_type.value,
            "primary_status": elig.primary_status.value,
            "can_recommend": elig.can_recommend and not formal_reasons,
            "can_rank_overall": elig.can_rank_overall and not formal_reasons,
            "diagnostic_can_recommend": not self.formal and elig.can_recommend,
            "diagnostic_can_rank_overall": not self.formal and elig.can_rank_overall,
            "trigger_reasons": elig.trigger_reasons,
            "scores": {
                "A": _pub(agg.score_a) if agg.score_a is not None else "未测",
                "B": _pub(agg.score_b) if agg.score_b is not None else "未测",
                "C": _pub(agg.score_c) if agg.score_c is not None else "未测",
                "D": _pub(agg.score_d_detail.score) if agg.score_d_detail.score is not None else agg.score_d_detail.status,
                "E": _pub(agg.score_e) if agg.score_e is not None else "未测",
                "Total": format_public_score(agg.total_score),
            },
            "bootstrap_cis": bootstrap_cis,
            "bootstrap_plan": {
                "iterations": bootstrap_iterations, "seed_prefix": "20261206", "index_sha256": estimates["C"].index_sha256,
                "group_counts": sorted(len(g) for g in strata_groups.values()),
                "index_format": "compact UTF-8 JSONL [b,stratum,indices] LF; b then UTF-8 stratum order",
            },
            "install_and_compat": e_env_info,
            "e_data_provenance": {
                "migration_units": "sealed" if has_sealed_migration_data else "public_dev",
                "audit_suite": "sealed" if audit_sealed else "public_dev",
                "main_suite": "sealed" if main_sealed else "unattested",
                "has_sealed_migration_data": has_sealed_migration_data,
                "install_matrix_harness_measured": e_harness_measured,
                "install_matrix_operator_verified": e_operator_verified,
                "e_unmeasured_reason": e_score_reason if agg.score_e is None else None,
            },
            "cost_verifiability": per_run_cost_status,
            **diagnostics.export(),
            "paraphrase_stability": {**pair_info, **compute_paraphrase_and_run_stability(originals, rewrites)},
            "human_review_queue_size": len(review_queue),
            "pending_human_review_count": pending_human_review,
            "paired_plan_counts": comparison_counts,
            "cost_question_plan": cost_plan,
            "resource_summary": {k: sum(c[k] for c in per_run_costs) if all(k in c for c in per_run_costs) else None
                                 for k in ("call_count", "input_tokens", "cached_input_tokens", "output_tokens", "retry_count")},
            "raw_metrics": {
                "c_grounded": agg.c_grounded,
                "c_uncertainty": agg.c_uncertainty,
                "c_boundary": agg.c_boundary,
                "hallucination_rate": agg.hallucination_rate,
                "strict_passes": agg.total_strict_passes,
                "planned_questions": agg.total_planned,
                "scheduled_questions": num_runs * sum(len(qids) for qids in cost_plan.values()),
                "valid_responses": agg.total_valid,
                "strict_pass_rate_valid": agg.total_strict_passes / agg.total_valid if agg.total_valid else None,
                "strict_pass_rate_planned": agg.total_strict_passes / agg.total_planned if agg.total_planned else None,
                "converted_total_cost_cny": agg.total_converted_cost,
                "actual_billed_cost_cny": agg.score_d_detail.actual_billed_cost,
                "unit_cost_u_cny": agg.score_d_detail.unit_cost_u if all_cost_verifiable else None,
                "u_ref_cny": u_ref if u_ref_ok else None,
                "effect_floor": effect_floor,
            },
            "runs": [asdict(r) for r in run_summaries],
            "migration_counts": {
                run.run_id: [asdict(unit) for unit in record.migration_units]
                for run, record in zip(run_summaries, per_run_generalization)
            },
        }
