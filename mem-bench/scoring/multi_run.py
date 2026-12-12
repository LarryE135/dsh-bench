"""§3.2 Multi-run primary score aggregation: quality averaged across runs, cost pooled by deliveries."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from fractions import Fraction

from .exact import ExactScore, is_finite_number, to_exact
from .metrics_abcde import ScoreDResult, compute_score_d, compute_total_score


@dataclass
class RunSummary:
    run_id: str
    score_a: Optional[float]
    score_b: Optional[float]
    score_c: Optional[float]
    score_e: Optional[float]
    c_grounded: Optional[float]
    c_uncertainty: Optional[float]
    c_boundary: Optional[float]
    converted_cost: Optional[float]
    actual_billed_cost: Optional[float]
    cost_verifiable: bool
    strict_pass_count: int
    planned_count: int
    valid_response_count: int
    confirmed_fabrication_count: int
    overall_coverage_rate: float
    key_stratum_coverage_rates: Dict[str, float] = field(default_factory=dict)
    severe_event_confirmed: bool = False
    contamination_confirmed: bool = False
    # v0.2.2 structured audit status (S-01 / S-04 / S-11). None = not reported = UNKNOWN, which
    # eligibility treats as fail-closed (not recommendable). Populate from
    # ScoreAResult.audit_missing_checkpoints, ScoreCResult.audit_missing_count and
    # ScoreCResult.infra_failure_count (see audit_fields_from_results()).
    a_audit_missing_checkpoints: Optional[int] = None
    c_audit_missing_answers: Optional[int] = None
    infra_failure_count: Optional[int] = None


def audit_fields_from_results(res_a: Any, res_c: Any, *extra_c: Any) -> Dict[str, Optional[int]]:
    """Helper for call sites: RunSummary(**..., **audit_fields_from_results(res_a, res_c, *mig_c)).
    ``extra_c`` are additional ScoreCResult objects of the same run (e.g. migration units)."""
    cs = (res_c,) + tuple(extra_c)

    def _cnt(obj: Any, name: str) -> Optional[int]:
        # v0.2.3: a result object that does not carry the counter is UNKNOWN (None), never 0.
        v = getattr(obj, name, None)
        if v is None or isinstance(v, bool) or not isinstance(v, int) or v < 0:
            return None
        return v

    def _sum(vals: Sequence[Optional[int]]) -> Optional[int]:
        return None if any(v is None for v in vals) else int(sum(vals))  # type: ignore[arg-type]

    return {
        "a_audit_missing_checkpoints": _cnt(res_a, "audit_missing_checkpoints"),
        "c_audit_missing_answers": _sum([_cnt(c, "audit_missing_count") for c in cs]),
        "infra_failure_count": _sum([_cnt(c, "infra_failure_count") for c in cs]),
    }


@dataclass
class MultiRunResult:
    score_a: Optional[float]
    score_b: Optional[float]
    score_c: Optional[float]
    score_d_detail: ScoreDResult
    score_e: Optional[float]
    total_score: Optional[float]
    c_grounded: Optional[float]
    c_uncertainty: Optional[float]
    c_boundary: Optional[float]
    hallucination_rate: Optional[float]
    total_strict_passes: int
    total_planned: int
    total_valid: int
    total_converted_cost: Optional[float]
    all_runs_coverage_passed: bool
    any_severe_event: bool
    any_contamination: bool
    run_count: int
    required_runs_complete: bool
    # v0.2.2: pooled audit status (None = at least one run did not report it -> unknown)
    a_audit_missing_checkpoints: Optional[int] = None
    c_audit_missing_answers: Optional[int] = None
    infra_failure_count: Optional[int] = None
    rerun_required: Optional[bool] = None
    # v0.2.3 (N-11): quality means (A/B/C/E) computed from a batch that still awaits an
    # infrastructure rerun (or whose infra count is unknown) are provisional, never final.
    quality_scores_provisional: bool = True


def _mean_if_all_present(values: Sequence[Optional[float]]) -> Optional[float]:
    """Exact equal-weight mean over runs (v0.2.3 N-1): three runs of exactly 0.70 average to
    exactly 0.70 (binary float gave 0.6999999999999998 and flipped the >= 70% threshold)."""
    if not values or any(v is None for v in values):
        return None
    if any(not is_finite_number(v) for v in values):  # NaN / inf / bool
        return None
    return ExactScore(sum((to_exact(v) for v in values), Fraction(0)) / len(values))


def _sum_if_all_reported(values: Sequence[Optional[int]]) -> Optional[int]:
    if not values or any(v is None for v in values):
        return None
    if any(isinstance(v, bool) or not isinstance(v, int) or v < 0 for v in values):
        raise ValueError(f"audit counters must be non-negative ints, got {list(values)}")
    return int(sum(values))


def aggregate_multi_run(
    runs: Sequence[RunSummary],
    u_ref: float,
    effect_floor: float,
    required_min_runs: int = 3,
    overall_coverage_min: float = 0.95,
    key_stratum_coverage_min: float = 0.90,
    required_key_strata: Optional[Sequence[str]] = None,
) -> MultiRunResult:
    """§3.2 exact multi-run rules:
    - A, B, C, E, and C's 3 sub-items: equal-weight arithmetic mean across all valid runs.
      If any required run is missing an auditable sub-score, that main score is None ('未测').
    - D: K = sum(converted_cost), H = sum(strict_pass), N = sum(planned). Check H/N >= effect_floor;
      if H > 0 and met, U = K / H, apply D formula ONCE. Never average per-run U or D.
    - Total = weighted sum of the 4 averaged quality scores + aggregated D (NOT average of per-run totals).
    - Hallucination rate = sum(confirmed_fabrications) / sum(valid_responses).
    - Coverage thresholds must pass on EVERY run and EVERY key stratum of every run.
    - Confirmed severe events never average away.

    v0.2.2:
    - run_ids must be unique (a duplicated run is not an extra run).
    - Coverage: every run must report key-stratum coverage; with ``required_key_strata`` given,
      every listed stratum must be present and pass in every run. An empty key-stratum map no
      longer passes vacuously (S-16).
    - Audit status (S-01/S-04/S-11): per-run audit counters are pooled; any unreported counter
      makes the pooled counter None (unknown). Any infrastructure failure => rerun_required and
      no main total score (§2 L43: 设施故障按冻结规则统一重跑).
    """
    ids = [r.run_id for r in runs]
    if len(set(ids)) != len(ids):
        raise ValueError(f"duplicate run_id in runs: {ids}")
    required_complete = len(runs) >= required_min_runs

    a_main = _mean_if_all_present([r.score_a for r in runs])
    b_main = _mean_if_all_present([r.score_b for r in runs])
    c_main = _mean_if_all_present([r.score_c for r in runs])
    e_main = _mean_if_all_present([r.score_e for r in runs])

    c_grounded = _mean_if_all_present([r.c_grounded for r in runs])
    c_uncertainty = _mean_if_all_present([r.c_uncertainty for r in runs])
    c_boundary = _mean_if_all_present([r.c_boundary for r in runs])

    total_h = sum(r.strict_pass_count for r in runs)
    total_n = sum(r.planned_count for r in runs)
    total_valid = sum(r.valid_response_count for r in runs)
    total_fab = sum(r.confirmed_fabrication_count for r in runs)

    all_cost_verifiable = bool(runs) and all(r.cost_verifiable and r.converted_cost is not None for r in runs)
    total_k = (
        ExactScore(sum((to_exact(r.converted_cost) for r in runs if r.converted_cost is not None), Fraction(0)))
        if all_cost_verifiable and all(is_finite_number(r.converted_cost) for r in runs) else None
    )
    if total_k is None:
        all_cost_verifiable = False
    actual_costs = [r.actual_billed_cost for r in runs if r.actual_billed_cost is not None]
    total_actual = (
        ExactScore(sum((to_exact(c) for c in actual_costs), Fraction(0)))
        if len(actual_costs) == len(runs) and runs and all(is_finite_number(c) for c in actual_costs) else None
    )

    d_res = compute_score_d(
        converted_full_cost=total_k,
        strict_pass_count=total_h,
        planned_count=total_n,
        u_ref=u_ref,
        effect_floor=effect_floor,
        cost_verifiable=all_cost_verifiable,
        actual_billed_cost=total_actual,
    )

    a_missing = _sum_if_all_reported([r.a_audit_missing_checkpoints for r in runs])
    c_missing = _sum_if_all_reported([r.c_audit_missing_answers for r in runs])
    infra = _sum_if_all_reported([r.infra_failure_count for r in runs])
    rerun_required: Optional[bool] = None if infra is None else (infra > 0)

    if rerun_required is True:
        # v0.2.3 (N-11): §2 L43 设施故障按冻结规则统一重跑 — the pooled H/N/K exclude the infra
        # rows, so the effect floor and U would be judged on a partial batch. D is not scored.
        d_res = ScoreDResult(
            None, None, u_ref, effect_floor, d_res.planned_pass_rate, d_res.converted_total_cost,
            d_res.actual_billed_cost, d_res.strict_pass_count, d_res.planned_count,
            "设施故障需重跑", f"infra_failures={infra}",
        )
    elif rerun_required is None:
        d_res.reason = (d_res.reason + ";" if d_res.reason else "") + "infra_failure_count_unreported"

    # v0.2.3 (N-11): the main total needs every run complete AND an explicitly reported zero
    # infrastructure-failure count; an unreported count (None) is unknown -> no main total.
    total_score = (
        compute_total_score(a_main, b_main, c_main, d_res.score, e_main)
        if (required_complete and rerun_required is False) else None
    )
    halluc_rate = ExactScore(Fraction(total_fab, total_valid)) if total_valid > 0 else None

    def _run_cov_ok(r: RunSummary) -> bool:
        if not is_finite_number(r.overall_coverage_rate) or to_exact(r.overall_coverage_rate) < to_exact(overall_coverage_min):
            return False
        rates = r.key_stratum_coverage_rates or {}
        if required_key_strata is not None:
            keys = list(required_key_strata)
            if not keys or any(k not in rates for k in keys):
                return False
        elif not rates:
            return False
        return all(is_finite_number(rate) and to_exact(rate) >= to_exact(key_stratum_coverage_min) for rate in rates.values())

    coverage_ok = bool(runs) and all(_run_cov_ok(r) for r in runs)

    return MultiRunResult(
        score_a=a_main,
        score_b=b_main,
        score_c=c_main,
        score_d_detail=d_res,
        score_e=e_main,
        total_score=total_score,
        c_grounded=c_grounded,
        c_uncertainty=c_uncertainty,
        c_boundary=c_boundary,
        hallucination_rate=halluc_rate,
        total_strict_passes=total_h,
        total_planned=total_n,
        total_valid=total_valid,
        total_converted_cost=total_k,
        all_runs_coverage_passed=coverage_ok,
        any_severe_event=any(r.severe_event_confirmed for r in runs),
        any_contamination=any(r.contamination_confirmed for r in runs),
        run_count=len(runs),
        required_runs_complete=required_complete,
        a_audit_missing_checkpoints=a_missing,
        c_audit_missing_answers=c_missing,
        infra_failure_count=infra,
        rerun_required=rerun_required,
        quality_scores_provisional=(rerun_required is not False),
    )
