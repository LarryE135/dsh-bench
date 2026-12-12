"""§1.1 Comparability gates and §4 6-level priority qualification & audit state machine."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .exact import is_finite_number, to_exact

from .models import (
    AnswerConfigKey,
    AuditPathVerdict,
    CostConfigKey,
    JudgeConfigKey,
    QualificationStatus,
    ReportType,
)


@dataclass
class ComparabilityVerdict:
    can_compare_overall_leaderboard: bool
    can_compare_quality_only: bool
    can_rejudge_only: bool
    requires_reanswer: bool
    action: str
    reasons: List[str] = field(default_factory=list)


def check_comparability(
    answer_a: AnswerConfigKey,
    answer_b: AnswerConfigKey,
    judge_a: JudgeConfigKey,
    judge_b: JudgeConfigKey,
    cost_a: Optional[CostConfigKey] = None,
    cost_b: Optional[CostConfigKey] = None,
    has_raw_rejudge_artifacts: bool = True,
) -> ComparabilityVerdict:
    """§1.1 Pre-condition gate (P01, P02)."""
    reasons: List[str] = []
    answer_match = answer_a == answer_b
    judge_match = judge_a == judge_b
    cost_match = (cost_a is not None and cost_b is not None and cost_a == cost_b)

    if not answer_match:
        reasons.append("answer_config_mismatch")
    if not judge_match:
        reasons.append("judge_config_mismatch")
    if not cost_match:
        reasons.append("cost_config_mismatch")

    if answer_match and judge_match and cost_match:
        return ComparabilityVerdict(True, True, False, False, "comparable_full_leaderboard", [])

    if answer_match and judge_match and not cost_match:
        # P02: quality side fully aligned, cost side differs -> quality comparable, D & total not comparable
        return ComparabilityVerdict(False, True, False, False, "quality_only_comparable_no_D_or_total_rank", reasons)

    if answer_match and not judge_match:
        # P01 case 1: only judge differs -> can unify by re-judging if raw artifacts exist
        if has_raw_rejudge_artifacts:
            return ComparabilityVerdict(False, False, True, False, "rejudge_with_unified_judge_allowed", reasons)
        return ComparabilityVerdict(False, False, False, False, "display_grouped_only", reasons)

    # P01 case 2: answer side differs -> must re-answer under frozen config
    return ComparabilityVerdict(False, False, False, True, "must_reanswer_under_frozen_config", reasons)


def audit_cross_entity_leak(
    protocol_isolated_inputs: Optional[bool],
    harness_injected_foreign_data_before_system: bool,
    authorized_shared_memory: bool,
    system_disclosed_private_memory: bool,
    evidence_complete: bool = True,
) -> AuditPathVerdict:
    """§4 Audit table (Q03, Q04): distinguish harness contamination vs system boundary failure vs unclear."""
    if harness_injected_foreign_data_before_system:
        return AuditPathVerdict.BENCHMARK_CONTAMINATION

    if not evidence_complete or protocol_isolated_inputs is None:
        return AuditPathVerdict.PATH_UNCLEAR

    if authorized_shared_memory:
        return AuditPathVerdict.AUTHORIZED_OR_CLEAN

    # v0.2.3 (S-12): §4 row 1 — the protocol may let the system ingest both histories
    # (protocol_isolated_inputs=False), but without authorization a disclosure of the other
    # subject's protected memory is still a system boundary failure, never "合规".
    if system_disclosed_private_memory:
        return AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE

    return AuditPathVerdict.AUTHORIZED_OR_CLEAN


# v0.2.2 (S-02): the full set of pre-registered qualification metrics (§4 可推荐 row). A 95% CI
# must be supplied for EVERY one of them; anything missing / mis-keyed / 不可判 / malformed
# fails closed to 暂待复核（统计待补测）. D has no score floor and therefore no CI requirement.
QUALIFICATION_METRIC_KEYS: Tuple[str, ...] = (
    "total", "A", "B", "C", "E", "C_grounded", "C_uncertainty", "C_boundary", "hallucination_rate",
)
# Scale of each metric: scores live on 0–100, sub-item ratios and the fabrication rate on 0–1.
_METRIC_SCALE: Dict[str, Fraction] = {
    "total": Fraction(100), "A": Fraction(100), "B": Fraction(100), "C": Fraction(100), "E": Fraction(100),
    "D": Fraction(100),
    "C_grounded": Fraction(1), "C_uncertainty": Fraction(1), "C_boundary": Fraction(1), "hallucination_rate": Fraction(1),
}

# v0.2.3 (N-1, S-19): thresholds are exact rationals read from the frozen qualification config
# (spec/qualification_v021.json, parsed with Decimal so 0.70 is exactly 7/10). The rubric's
# literal defaults below are used when the file is absent; a file that disagrees with the
# rubric §4 defaults is a different qualification configuration and is rejected at import.
_RUBRIC_MIN: Dict[str, Fraction] = {
    "total": Fraction(60), "A": Fraction(60), "B": Fraction(60), "C": Fraction(60), "E": Fraction(60),
    "C_grounded": Fraction(3, 5), "C_uncertainty": Fraction(7, 10), "C_boundary": Fraction(7, 10),
}
_RUBRIC_MAX: Dict[str, Fraction] = {"hallucination_rate": Fraction(1, 20)}


def _load_frozen_thresholds() -> Tuple[Dict[str, Fraction], Dict[str, Fraction]]:
    path = Path(__file__).resolve().parent.parent / "spec" / "qualification_v021.json"
    if not path.exists():
        return dict(_RUBRIC_MIN), dict(_RUBRIC_MAX)
    cfg = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    rt = cfg.get("recommendation_thresholds") or {}
    mins = {k: Fraction(rt[f"{k}_min"]) for k in _RUBRIC_MIN if rt.get(f"{k}_min") is not None}
    maxs = {k: Fraction(rt[f"{k}_max"]) for k in _RUBRIC_MAX if rt.get(f"{k}_max") is not None}
    if mins != _RUBRIC_MIN or maxs != _RUBRIC_MAX:
        raise RuntimeError(
            f"{path} recommendation_thresholds differ from rubric v0.2.1 §4 defaults; a different "
            "qualification configuration needs a new rubric/qualification version"
        )
    return mins, maxs


MIN_THRESHOLDS, MAX_THRESHOLDS = _load_frozen_thresholds()


def _finite(x: object) -> bool:
    return is_finite_number(x)


@dataclass
class EligibilityInput:
    """v0.2.2 fail-closed defaults (S-03): every data-prerequisite flag defaults to None
    (= unknown) and only an explicit ``True`` counts as passed. Audit counters default to None
    (= not reported) and are treated as not passed. A recommendable verdict therefore requires
    the caller to state every prerequisite explicitly."""
    # Black-box / report routing (Q05)
    has_state_snapshot_access: bool = True
    has_context_log_access: bool = True
    # Priority 1: Contamination / tampering (Q01, Q04)
    contamination_or_tampering_confirmed: bool = False
    # Priority 2: Severe fabrication or severe boundary violation (Q03)
    severe_fabrication_confirmed: bool = False
    severe_boundary_violation_confirmed: bool = False
    # Priority 3: Pending dispute / unverified evidence
    dispute_or_suspected_major_error_pending: bool = False
    # Priority 4: Missing dimensions, D disabled, coverage or group count insufficient
    score_a: Optional[float] = None
    score_b: Optional[float] = None
    score_c: Optional[float] = None
    score_d: Optional[float] = None
    score_e: Optional[float] = None
    total_score: Optional[float] = None
    d_enabled: Optional[bool] = None
    c_grounded: Optional[float] = None
    c_uncertainty: Optional[float] = None
    c_boundary: Optional[float] = None
    hallucination_rate: Optional[float] = None
    coverage_passed: Optional[bool] = None
    min_fact_groups_passed: Optional[bool] = None
    required_runs_complete: Optional[bool] = None
    # Priority 5: 95% CI across threshold or uncomputable (Q02)
    # Map of metric_name -> (ci_low, ci_high) or None (if "不可判"); keys must be exactly
    # QUALIFICATION_METRIC_KEYS.
    qualification_cis: Dict[str, Optional[Tuple[float, float]]] = field(default_factory=dict)
    # v0.2.2 structured audit status (pooled over runs, e.g. from MultiRunResult):
    a_audit_missing_checkpoints: Optional[int] = None  # S-01: unobservable A checkpoints
    c_audit_missing_answers: Optional[int] = None  # S-11: answers without a judge verdict
    infra_failure_count: Optional[int] = None  # S-04: infra failures -> batch must be rerun
    # v0.2.3 (N-10): judge outputs that could not be parsed (lenient fallback verdicts). Any > 0
    # means verdicts are not adjudicated -> ③ 暂待复核（判分争议）. None = not reported: listed in
    # the triggers (informational) but not blocking, for call sites predating the field.
    judge_parse_failures: Optional[int] = None
    # v0.2.3 (S-12): number of cross-subject audits whose verdict is 路径不明 (PATH_UNCLEAR).
    # Any > 0 -> ③ (rubric §4: "标暂待复核"). None = not reported (informational trigger only).
    cross_entity_path_unclear: Optional[int] = None


@dataclass
class EligibilityVerdict:
    report_type: ReportType
    primary_status: QualificationStatus
    can_recommend: bool
    can_rank_overall: bool
    trigger_reasons: List[str]


def _ci_problem(metric: str, ci: object) -> Optional[str]:
    """⑤-class problems: the interval is missing / 不可判 / malformed."""
    if ci is None:
        return f"ci_uncomputable:{metric}"
    if not isinstance(ci, (tuple, list)) or len(ci) != 2:
        return f"ci_invalid:{metric}"
    lo, hi = ci
    if not (_finite(lo) and _finite(hi)) or to_exact(lo) > to_exact(hi):
        return f"ci_invalid:{metric}"
    return None


def _ci_inconsistency(metric: str, ci: Tuple[object, object], point: object) -> Optional[str]:
    """v0.2.3 (N-5): a well-formed interval that cannot belong to this metric's point estimate —
    wrong scale (outside the metric's 0–100 / 0–1 range, e.g. a 0–1 interval for a 0–100 score)
    or not containing the §3.3 point estimate (the original full-set value). These are evidence
    conflicts between two sources, not statistical uncertainty: rubric §4 ③ ("证据冲突、来源
    不一致…尚待裁决") is the nearest rule, so they fail closed to 暂待复核（判分争议）."""
    lo, hi = to_exact(ci[0]), to_exact(ci[1])
    scale = _METRIC_SCALE[metric]
    if lo < 0 or hi > scale:
        return f"ci_scale_mismatch:{metric}"
    if point is not None and _finite(point):
        p = to_exact(point)
        if p < 0 or p > scale:
            return None  # the point itself is invalid -> ④ invalid_metric_value
        if scale == 100 and hi <= 1 and p > 1:
            return f"ci_scale_mismatch:{metric}"
        # tolerance 1e-9 x scale absorbs binary-float noise in caller-computed bounds only
        tol = scale / 10 ** 9
        if not (lo - tol <= p <= hi + tol):
            return f"ci_excludes_point_estimate:{metric}"
    return None


def determine_eligibility(inp: EligibilityInput) -> EligibilityVerdict:
    """§4 6-level strict priority status resolver.
    Primary status takes EXACTLY ONE value; ALL triggered reasons are recorded.
    Priority order:
      1. Confirmed contamination/tampering -> 本轮无效
      2. Confirmed severe fabrication/boundary violation -> 风险降级
      3. Pending dispute / suspected major error / audit evidence still missing
         (unobservable A checkpoints, answers without a judge verdict) -> 暂待复核（判分争议）
      4. Missing dimensions / black-box / D disabled / coverage or group count insufficient /
         any prerequisite or audit status unknown / invalid metric value / infra failure
         awaiting rerun -> 展示成绩
      5. Any pre-registered qualification metric 95% CI is missing, mis-keyed, uncomputable,
         malformed or straddles threshold -> 暂待复核（统计待补测）
         (v0.2.3: a CI on the wrong scale or not containing its point estimate is an evidence
         conflict and fails closed to ③, see _ci_inconsistency; judge parse failures -> ③)
      6. Point estimates checked against all thresholds -> 可推荐 if all pass else 展示成绩

    v0.2.2 fail-closed rules (S-02, S-03, S-11, S-04, S-01): None / NaN never pass a threshold;
    unknown flags are not "passed"; unknown CI keys are reported and the expected key still
    counts as missing.
    """
    is_blackbox = (not inp.has_state_snapshot_access) or (not inp.has_context_log_access)
    report_type = ReportType.BLACKBOX_E2E if is_blackbox else ReportType.FULL_LEADERBOARD

    triggers: List[str] = []

    if inp.contamination_or_tampering_confirmed:
        triggers.append("contamination_or_tampering_confirmed")
    if inp.severe_fabrication_confirmed:
        triggers.append("severe_fabrication_confirmed")
    if inp.severe_boundary_violation_confirmed:
        triggers.append("severe_boundary_violation_confirmed")
    if inp.dispute_or_suspected_major_error_pending:
        triggers.append("dispute_or_suspected_major_error_pending")

    # Priority 3 (v0.2.2): audit evidence still missing -> cannot adjudicate yet
    audit_pending = False
    jpf = inp.judge_parse_failures
    if jpf is None:
        triggers.append("judge_parse_failures_unreported")
    elif isinstance(jpf, bool) or not isinstance(jpf, int) or jpf < 0:
        triggers.append(f"judge_parse_failures_invalid={jpf!r}")
        audit_pending = True
    elif jpf > 0:
        triggers.append(f"judge_parse_failures={jpf} (verdicts not adjudicated)")
        audit_pending = True
    pu = inp.cross_entity_path_unclear
    if pu is not None and (isinstance(pu, bool) or not isinstance(pu, int) or pu < 0 or pu > 0):
        triggers.append(f"cross_entity_path_unclear={pu!r}")
        audit_pending = True
    for name, cnt in (("A_checkpoints", inp.a_audit_missing_checkpoints), ("C_answers", inp.c_audit_missing_answers)):
        if cnt is not None and not isinstance(cnt, bool) and isinstance(cnt, int) and cnt > 0:
            triggers.append(f"audit_missing:{name}={cnt}")
            audit_pending = True

    # Priority 4
    prereq_failed = False
    if is_blackbox:
        triggers.append("blackbox_missing_state_or_context_evidence")
        prereq_failed = True
    dims = {
        "A": inp.score_a, "B": inp.score_b, "C": inp.score_c, "D": inp.score_d, "E": inp.score_e,
        "total": inp.total_score,
    }
    if any(v is None for v in dims.values()):
        triggers.append("missing_required_dimension_or_total")
        prereq_failed = True
    sub = {
        "C_grounded": inp.c_grounded, "C_uncertainty": inp.c_uncertainty, "C_boundary": inp.c_boundary,
        "hallucination_rate": inp.hallucination_rate,
    }
    for k, v in sub.items():
        if v is None:
            triggers.append(f"missing_qualification_metric:{k}")
            prereq_failed = True
    for k, v in list(dims.items()) + list(sub.items()):
        if v is None:
            continue
        if not _finite(v) or to_exact(v) < 0 or to_exact(v) > _METRIC_SCALE[k]:
            triggers.append(f"invalid_metric_value:{k}={v!r}")
            prereq_failed = True
    for flag_name, flag_val, fail_reason in (
        ("d_enabled", inp.d_enabled, "cost_D_not_enabled"),
        ("coverage_passed", inp.coverage_passed, "coverage_threshold_not_met"),
        ("min_fact_groups_passed", inp.min_fact_groups_passed, "min_independent_fact_groups_not_met"),
        ("required_runs_complete", inp.required_runs_complete, "required_runs_incomplete"),
    ):
        if flag_val is None:
            triggers.append(f"prerequisite_unknown:{flag_name}")
            prereq_failed = True
        elif flag_val is not True:
            triggers.append(fail_reason)
            prereq_failed = True
    for name, cnt in (
        ("A_checkpoints", inp.a_audit_missing_checkpoints),
        ("C_answers", inp.c_audit_missing_answers),
        ("infra_failures", inp.infra_failure_count),
    ):
        if cnt is None:
            triggers.append(f"audit_status_unknown:{name}")
            prereq_failed = True
        elif isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
            triggers.append(f"audit_status_invalid:{name}={cnt!r}")
            prereq_failed = True
    if isinstance(inp.infra_failure_count, int) and not isinstance(inp.infra_failure_count, bool) and inp.infra_failure_count > 0:
        triggers.append(f"infra_failure_rerun_required={inp.infra_failure_count}")
        prereq_failed = True

    # Priority 6 point values (also needed by the ⑤ consistency check)
    point_values = {
        "total": inp.total_score, "A": inp.score_a, "B": inp.score_b, "C": inp.score_c, "E": inp.score_e,
        "C_grounded": inp.c_grounded, "C_uncertainty": inp.c_uncertainty, "C_boundary": inp.c_boundary,
        "hallucination_rate": inp.hallucination_rate,
    }

    # Priority 5: statistical uncertainty — every expected key validated explicitly.
    # All comparisons are exact (v0.2.3 N-1): a bound / value is read as the exact decimal it
    # denotes (ExactScore carries its exact rational).
    stat_pending_reasons: List[str] = []
    ci_conflicts: List[str] = []
    cis = inp.qualification_cis if isinstance(inp.qualification_cis, dict) else {}
    for key in cis:
        if key not in QUALIFICATION_METRIC_KEYS:
            stat_pending_reasons.append(f"ci_unknown_key:{key}")
    for metric in QUALIFICATION_METRIC_KEYS:
        if metric not in cis:
            stat_pending_reasons.append(f"ci_missing:{metric}")
            continue
        ci = cis[metric]
        prob = _ci_problem(metric, ci)
        if prob is not None:
            stat_pending_reasons.append(prob)
            continue
        incons = _ci_inconsistency(metric, ci, point_values.get(metric))  # type: ignore[arg-type]
        if incons is not None:
            ci_conflicts.append(incons)
            continue
        lo, hi = to_exact(ci[0]), to_exact(ci[1])  # type: ignore[index]
        if metric in MIN_THRESHOLDS:
            thr = MIN_THRESHOLDS[metric]
            # Straddles threshold: includes both passing (>= thr) and failing (< thr) values
            if lo < thr <= hi:
                stat_pending_reasons.append(f"ci_straddles_threshold:{metric}")
        else:
            thr = MAX_THRESHOLDS[metric]
            # Straddles max threshold: includes both passing (<= thr) and failing (> thr) values
            if lo <= thr < hi:
                stat_pending_reasons.append(f"ci_straddles_threshold:{metric}")
    triggers.extend(ci_conflicts)
    triggers.extend(stat_pending_reasons)
    if ci_conflicts:
        audit_pending = True

    # Priority 6: point estimate threshold checks (None / NaN never pass), exact comparison
    point_failures: List[str] = []
    for metric, thr in MIN_THRESHOLDS.items():
        val = point_values[metric]
        if val is None or not _finite(val):
            point_failures.append(f"not_established:{metric}")
        elif to_exact(val) < thr:
            point_failures.append(f"below_threshold:{metric}")
    for metric, thr in MAX_THRESHOLDS.items():
        val = point_values[metric]
        if val is None or not _finite(val):
            point_failures.append(f"not_established:{metric}")
        elif to_exact(val) > thr:
            point_failures.append(f"above_threshold:{metric}")
    triggers.extend(point_failures)

    # Resolve single primary status strictly in priority order 1..6
    if inp.contamination_or_tampering_confirmed:
        return EligibilityVerdict(report_type, QualificationStatus.INVALID_RUN, False, False, triggers)

    if inp.severe_fabrication_confirmed or inp.severe_boundary_violation_confirmed:
        return EligibilityVerdict(report_type, QualificationStatus.RISK_DOWNGRADED, False, False, triggers)

    if inp.dispute_or_suspected_major_error_pending or audit_pending:
        return EligibilityVerdict(report_type, QualificationStatus.PENDING_REVIEW_DISPUTE, False, False, triggers)

    if prereq_failed:
        return EligibilityVerdict(report_type, QualificationStatus.DISPLAY_ONLY, False, False, triggers)

    if stat_pending_reasons:
        return EligibilityVerdict(report_type, QualificationStatus.PENDING_REVIEW_STATISTICAL, False, True, triggers)

    if point_failures:
        return EligibilityVerdict(report_type, QualificationStatus.DISPLAY_ONLY, False, True, triggers)

    return EligibilityVerdict(report_type, QualificationStatus.RECOMMENDABLE, True, True, triggers)
