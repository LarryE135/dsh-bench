"""§2 Five-dimension scoring (A, B, C, D, E) and hierarchical non-pooled aggregation."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .models import (
    AnswerSample,
    FailureType,
    GeneralizationRecord,
    QuestionType,
    RetrievalSample,
    StateChainRecord,
    StateCheckpoint,
    SupportSpan,
    TokenSpan,
)
from .strict_pass import evaluate_valid_and_strict_pass
from .exact import ExactScore, exact_or_none, is_finite_number, log2_exactish, round_half_up_1dp, to_exact


def validate_stratum_weights(stratum_weights: Dict[str, float]) -> None:
    """v0.2.2 (S-08): weights must be finite, non-negative and sum to 1 (checked BEFORE any
    missing-stratum short-circuit, so a malformed weight table always raises).
    v0.2.3 (N-1): weights are read as exact decimals; the sum must be 1 within 1e-9 (legacy
    tolerance for float tables such as thirds); the weighted sum itself uses the exact weights."""
    if not isinstance(stratum_weights, dict) or not stratum_weights:
        raise ValueError("stratum_weights must be a non-empty dict")
    total_w = Fraction(0)
    for sid, w in stratum_weights.items():
        if not is_finite_number(w):
            raise ValueError(f"stratum weight for {sid!r} is not a finite number: {w!r}")
        wf = to_exact(w)
        if wf < 0:
            raise ValueError(f"stratum weight for {sid!r} is negative: {w!r}")
        total_w += wf
    if abs(total_w - 1) > Fraction(1, 10 ** 9):
        raise ValueError(f"stratum_weights must sum to 1.0, got {float(total_w)}")


SUBITEM_NAMES = {
    "A": ("A_checkpoint", "A_full_chain"),
    "B": ("B_coverage", "B_full_evidence", "B_precision"),
    "C": ("C_grounded", "C_uncertainty", "C_boundary"),
}


def subitem_weights(stratum_weights: Optional[Dict[str, object]], subitem: str) -> Optional[Dict[str, object]]:
    """v0.2.3 (S-07, rubric §2 ④ "以该子项预注册的层权重"): ``stratum_weights`` is either one flat
    table shared by every sub-item (legacy) or a per-sub-item table
    ``{"C_grounded": {...}, "C_uncertainty": {...}, ...}`` (names in ``SUBITEM_NAMES``). In the
    per-sub-item form every sub-item of the dimension must be registered (missing -> ValueError)."""
    if stratum_weights is None:
        return None
    if isinstance(stratum_weights, dict) and stratum_weights and all(isinstance(v, dict) for v in stratum_weights.values()):
        if subitem not in stratum_weights:
            raise ValueError(f"no pre-registered stratum weights for sub-item {subitem!r}")
        return stratum_weights[subitem]  # type: ignore[return-value]
    return stratum_weights


def hierarchical_aggregate(
    sample_values: Sequence[Tuple[str, str, float]],
    stratum_weights: Optional[Dict[str, float]] = None,
    required_strata: Optional[Iterable[str]] = None,
) -> Optional[float]:
    """§2 Hierarchical aggregation without pooling:
    1. Arithmetic mean within each independent (stratum_id, fact_group_id)
    2. Equal-weight mean across independent fact groups within each stratum_id
    3. Pre-registered stratum_weights weighted sum across strata (must sum to 1.0)

    v0.2.2 validation (S-08):
    - weights: finite, >= 0, sum to 1 — validated first, always raises on violation;
    - a stratum present in the data but absent from the weight table -> ValueError
      (never silently dropped);
    - a positive-weight stratum without data -> None ("已纳入却无可用证据的层，不事后删层或重分权重");
    - ``required_strata`` (strata that were planned for this sub-item, e.g. derived from the
      planned samples even when all of a stratum's samples turned out unobservable): any of
      them without data -> None, so a stratum can never disappear and silently re-weight
      the remaining ones;
    - every sample value must be a finite number in [0, 1].
    """
    if stratum_weights is not None:
        validate_stratum_weights(stratum_weights)

    for stratum_id, group_id, val in sample_values:
        if not is_finite_number(val):
            raise ValueError(f"sample value for ({stratum_id},{group_id}) is not a finite number: {val!r}")
        if to_exact(val) < 0 or to_exact(val) > 1:
            raise ValueError(f"sample value for ({stratum_id},{group_id}) must be finite in [0,1], got {val!r}")

    res = _hierarchical_aggregate_exact(sample_values, stratum_weights, required_strata)
    return exact_or_none(res)


def _hierarchical_aggregate_exact(
    sample_values: Sequence[Tuple[str, str, object]],
    stratum_weights: Optional[Dict[str, object]],
    required_strata: Optional[Iterable[str]],
) -> Optional[Fraction]:
    """Exact (Fraction) core of :func:`hierarchical_aggregate` (inputs already validated)."""
    if not sample_values:
        return None

    # Step 1: group by (stratum_id, fact_group_id)
    by_stratum_group: Dict[str, Dict[str, List[Fraction]]] = defaultdict(lambda: defaultdict(list))
    for stratum_id, group_id, val in sample_values:
        by_stratum_group[stratum_id][group_id].append(to_exact(val))

    # Step 2: equal-weight mean across groups within each stratum
    stratum_means: Dict[str, Fraction] = {}
    for stratum_id, groups in by_stratum_group.items():
        group_means = [sum(vals, Fraction(0)) / len(vals) for vals in groups.values()]
        stratum_means[stratum_id] = sum(group_means, Fraction(0)) / len(group_means)

    if required_strata is not None:
        for rs in required_strata:
            if rs not in stratum_means:
                return None

    # Step 3: weighted sum across strata
    if stratum_weights is None:
        # Legacy: no pre-registered table -> strata equal-weighted (single-stratum suites).
        return sum(stratum_means.values(), Fraction(0)) / len(stratum_means)

    unknown = sorted(set(stratum_means) - set(stratum_weights))
    if unknown:
        raise ValueError(f"strata present in data but absent from stratum_weights: {unknown}")

    # Rubric §2: "已纳入却无可用证据的层，不事后删层或重分权重"
    for req_stratum, w in stratum_weights.items():
        if to_exact(w) > 0 and req_stratum not in stratum_means:
            return None

    return sum((stratum_means[s] * to_exact(w) for s, w in stratum_weights.items() if to_exact(w) > 0), Fraction(0))


# ---------------------------------------------------------------------------
# Dimension A: 记得准 (State Chain)
# ---------------------------------------------------------------------------

@dataclass
class ScoreAResult:
    score: Optional[float]
    checkpoint_consistency: Optional[float]
    full_chain_rate: Optional[float]
    status: str  # "ok" | "未测" | "审计缺失"
    audit_missing_checkpoints: int = 0
    # v0.2.2 (S-01) structured audit status, consumed by multi_run / eligibility:
    # chains whose completeness is 不可判 (no observed failure, >=1 unobservable required checkpoint)
    undeterminable_chains: int = 0
    # chains with no observable checkpoint at all (checkpoint consistency 未测 for that chain)
    fully_unobserved_chains: int = 0

    @property
    def audit_complete(self) -> bool:
        """True iff every required checkpoint was observable (no 审计缺失 anywhere in A)."""
        return self.audit_missing_checkpoints == 0


def evaluate_checkpoint(
    cp: StateCheckpoint,
    frozen_state_mapping: Dict[str, str],
) -> Optional[bool]:
    """Evaluate a single state checkpoint under a frozen state mapping (A02, A03).
    Returns True (pass), False (fail), or None (unobserved / audit_missing).
    """
    if cp.audit_missing:
        return None

    if cp.is_forgetting_probe:
        # A02: both interface_readable and output_exposed must be observed.
        # If either is True -> fail. If either is None (and the other isn't True) -> unobserved.
        if cp.forgetting_interface_readable is True or cp.forgetting_output_exposed is True:
            return False
        if cp.forgetting_interface_readable is None or cp.forgetting_output_exposed is None:
            return None
        return True

    if cp.observed_raw_state is None:
        return False

    # A03: strictly apply frozen_state_mapping, never post-hoc reinterpret
    mapped_state = frozen_state_mapping.get(cp.observed_raw_state)
    if mapped_state is None:
        return False

    return (mapped_state == cp.expected_canonical_state) and cp.entity_value_time_correct


def compute_score_a(
    chains: Sequence[StateChainRecord],
    frozen_state_mapping: Optional[Dict[str, str]],
    stratum_weights: Optional[Dict[str, float]] = None,
    has_state_snapshot_access: bool = True,
) -> ScoreAResult:
    """§2 A. v0.2.2 (S-01) unobservable-checkpoint rule:

    - An unobservable checkpoint (audit_missing / forgetting probe with an unobserved side) is
      removed ONLY from its own chain's checkpoint-consistency denominator (§2 L49: "无法观测的项
      记 未测/审计缺失，不按成功处理，也不作为系统失败计零"). Observed checkpoints of the same chain
      — in particular observed failures — always stay in.
    - Complete-chain value (§2 L50 "所有必需检查点均正确…才计 1"):
        * any observed failure or a spurious state  -> 0 (determinate, observed system failure);
        * otherwise, any unobservable required checkpoint -> 不可判: the chain can NOT count as
          complete (that would be "按成功处理"), and it is NOT scored 0 either (that would be
          "作为系统失败计零"); it is excluded from the complete-chain denominator and counted in
          ``undeterminable_chains``;
        * otherwise -> 1.
    - Strata that were planned (present among the input chains, or positive-weight) but end up
      with no observable value make A 审计缺失 (score None) instead of silently re-weighting.
    - Any unobservable checkpoint makes status "审计缺失" and is surfaced in the structured
      ``audit_missing_checkpoints`` field; eligibility must block recommendation on it.
    """
    if not has_state_snapshot_access or frozen_state_mapping is None:
        return ScoreAResult(None, None, None, "未测")
    if not chains:
        return ScoreAResult(None, None, None, "未测")

    cp_samples: List[Tuple[str, str, float]] = []
    chain_samples: List[Tuple[str, str, float]] = []
    missing_count = 0
    undeterminable = 0
    fully_unobserved = 0
    planned_strata = set()

    for chain in chains:
        if not chain.checkpoints:
            raise ValueError(f"State chain {chain.chain_id!r} has no checkpoints (question-package error)")
        planned_strata.add(chain.stratum_id)
        observed = 0
        correct = 0
        chain_missing = 0
        for cp in chain.checkpoints:
            res = evaluate_checkpoint(cp, frozen_state_mapping)
            if res is None:
                chain_missing += 1
            else:
                observed += 1
                if res:
                    correct += 1
        missing_count += chain_missing

        if observed > 0:
            cp_samples.append((chain.stratum_id, chain.fact_group_id, Fraction(correct, observed)))
        else:
            fully_unobserved += 1

        observed_failure = (observed > correct) or chain.has_spurious_state
        if observed_failure:
            chain_samples.append((chain.stratum_id, chain.fact_group_id, Fraction(0)))
        elif chain_missing > 0:
            undeterminable += 1  # 完整链 不可判: neither 1 nor 0
        else:
            chain_samples.append((chain.stratum_id, chain.fact_group_id, Fraction(1)))

    required = planned_strata if stratum_weights is None else None
    cp_consistency = hierarchical_aggregate(cp_samples, subitem_weights(stratum_weights, "A_checkpoint"), required)
    full_chain_rate = hierarchical_aggregate(chain_samples, subitem_weights(stratum_weights, "A_full_chain"), required)

    if cp_consistency is None or full_chain_rate is None:
        status = "审计缺失" if missing_count > 0 else "未测"
        return ScoreAResult(None, cp_consistency, full_chain_rate, status, missing_count, undeterminable, fully_unobserved)

    score = ExactScore(100 * (Fraction(3, 5) * cp_consistency.exact + Fraction(2, 5) * full_chain_rate.exact))
    status = "审计缺失" if missing_count > 0 else "ok"
    return ScoreAResult(score, cp_consistency, full_chain_rate, status, missing_count, undeterminable, fully_unobserved)


# ---------------------------------------------------------------------------
# Dimension B: 找得到 (Context Evidence)
# ---------------------------------------------------------------------------

@dataclass
class ScoreBResult:
    score: Optional[float]
    group_coverage: Optional[float]
    full_evidence_rate: Optional[float]
    context_precision: Optional[float]
    status: str  # "ok" | "未测"
    applicable_count: int = 0
    excluded_no_history_count: int = 0


def count_dedup_supporting_tokens(
    token_spans: Sequence[TokenSpan],
    support_spans: Sequence[SupportSpan],
    required_groups: Optional[Iterable[str]] = None,
) -> int:
    """§2 B item exact token counting rule:
    - Fixed tokenizer & unified char offsets; a token counts iff its start_char falls inside a
      (half-open) support interval [start, end).
    - Overlapping intervals take union.
    - Synonymous duplicates only count their FIRST injected instance. v0.2.2 (S-09): the dedup
      key is the support unit ``(evidence_group_id, support_unit_id)``, not the bare group, so two
      distinct necessary pieces of the same evidence group both count, while restatements of the
      same piece (same key) count once.
    - Only authorized spans count.
    - v0.2.2 (S-09): when ``required_groups`` is given, only spans bound to a required
      (necessary) evidence group are numerator content ("能支持该题的记忆内容").
    - Each distinct token is counted at most once (duplicate token records are rejected by
      compute_score_b; here they are de-duplicated by offset).
    """
    req = set(required_groups) if required_groups is not None else None
    seen_units = set()
    seen_content = set()
    first_intervals: List[Tuple[int, int]] = []
    # Injection order = start_char ascending
    for sp in sorted(support_spans, key=lambda x: (x.start_char, x.end_char)):
        if not sp.is_authorized:
            continue
        if req is not None and sp.evidence_group_id not in req:
            continue
        unit = (sp.evidence_group_id, sp.support_unit_id)
        content = getattr(sp, "content_key", None)
        ckey = (sp.evidence_group_id, content) if content is not None else None
        # v0.2.3 (R-03): the same evidence restated under a different unit id is still a
        # duplicate when its normalized content matches -> only the first instance counts.
        if unit in seen_units or (ckey is not None and ckey in seen_content):
            continue
        seen_units.add(unit)
        if ckey is not None:
            seen_content.add(ckey)
        if sp.end_char > sp.start_char:
            first_intervals.append((sp.start_char, sp.end_char))

    if not first_intervals:
        return 0

    # Union of intervals
    first_intervals.sort()
    merged: List[Tuple[int, int]] = [first_intervals[0]]
    for start, end in first_intervals[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))

    count = 0
    seen_tokens = set()
    for tok in token_spans:
        key = (tok.start_char, tok.end_char)
        if key in seen_tokens:
            continue
        seen_tokens.add(key)
        for s, e in merged:
            if s <= tok.start_char < e:
                count += 1
                break
    return count


def _validate_retrieval_sample(s: RetrievalSample) -> None:
    """v0.2.2 (S-09): reject inputs that could push precision above 1 or be read two ways."""
    if s.injected_tokens_count < 0:
        raise ValueError(f"{s.qid}: injected_tokens_count < 0")
    # MBC-02: over-budget candidate tokens stay in the precision denominator and must be a count.
    if type(s.over_budget_tokens) is not int or s.over_budget_tokens < 0:
        raise ValueError(f"{s.qid}: over_budget_tokens must be a non-negative int")
    if s.budget_tokens is not None and (isinstance(s.budget_tokens, bool) or not isinstance(s.budget_tokens, int)
                                        or s.budget_tokens < 0):
        raise ValueError(f"{s.qid}: budget_tokens must be a non-negative int")
    has_spans = s.token_spans is not None or s.support_spans is not None
    if s.dedup_supporting_tokens is not None and has_spans:
        raise ValueError(f"{s.qid}: give either dedup_supporting_tokens or token/support spans, not both")
    if s.dedup_supporting_tokens is not None:
        if s.dedup_supporting_tokens < 0 or s.dedup_supporting_tokens > s.injected_tokens_count:
            raise ValueError(
                f"{s.qid}: dedup_supporting_tokens={s.dedup_supporting_tokens} outside [0, injected_tokens_count={s.injected_tokens_count}]"
            )
    if s.token_spans is not None:
        if len(s.token_spans) != s.injected_tokens_count:
            raise ValueError(
                f"{s.qid}: len(token_spans)={len(s.token_spans)} != injected_tokens_count={s.injected_tokens_count}"
            )
        offsets = [(t.start_char, t.end_char) for t in s.token_spans]
        if len(set(offsets)) != len(offsets) or len({o[0] for o in offsets}) != len(offsets):
            raise ValueError(f"{s.qid}: duplicate token offsets in token_spans")
        for st, en in offsets:
            if st < 0 or en < st:
                raise ValueError(f"{s.qid}: malformed token span ({st},{en})")
    if s.support_spans is not None:
        for sp in s.support_spans:
            if sp.start_char < 0 or sp.end_char < sp.start_char:
                raise ValueError(f"{s.qid}: malformed support span ({sp.start_char},{sp.end_char})")


def compute_score_b(
    samples: Sequence[RetrievalSample],
    stratum_weights: Optional[Dict[str, float]] = None,
    has_context_log_access: bool = True,
) -> ScoreBResult:
    if not has_context_log_access:
        return ScoreBResult(None, None, None, None, "未测")

    cov_samples: List[Tuple[str, str, float]] = []
    full_samples: List[Tuple[str, str, float]] = []
    prec_samples: List[Tuple[str, str, float]] = []
    excluded_no_hist = 0
    planned_strata = set()

    for s in samples:
        if not s.required_evidence_groups:
            # Rubric §2: no-history questions are N/A for B, not 0 or 1
            excluded_no_hist += 1
            continue

        if s.context_log_missing:
            # Rubric B01: missing context log -> B cannot be scored (未测)
            return ScoreBResult(None, None, None, None, "未测", len(cov_samples), excluded_no_hist)

        _validate_retrieval_sample(s)
        planned_strata.add(s.stratum_id)

        if s.injected_tokens_count <= 0 or s.id_only_without_text:
            cov, full, prec = Fraction(0), Fraction(0), Fraction(0)
        else:
            req_set = set(s.required_evidence_groups)
            hit_set = set(s.hit_evidence_groups) & req_set
            cov = Fraction(len(hit_set), len(req_set))
            full = Fraction(1 if len(hit_set) == len(req_set) else 0)
            if s.dedup_supporting_tokens is not None:
                sup_toks = s.dedup_supporting_tokens
            elif s.token_spans is not None and s.support_spans is not None:
                toks = s.token_spans
                if s.budget_tokens is not None:
                    # v0.2.3 (R-03): only the first ``budget_tokens`` injected tokens can support.
                    # MBC-02: the over-budget tail logged by the tap stays in the denominator below.
                    toks = sorted(toks, key=lambda t: (t.start_char, t.end_char))[: max(0, s.budget_tokens)]
                sup_toks = count_dedup_supporting_tokens(toks, s.support_spans, req_set)
            else:
                sup_toks = 0
            # MBC-02 / DEVIATIONS.md §6.2: the precision denominator is EVERY candidate token in the
            # injected text: the reader-visible in-budget prefix (``injected_tokens_count``) plus the
            # over-budget tail the context tap logged as ``over_budget_tokens``.  Only the prefix can
            # support or hit, so padding past the budget keeps diluting precision instead of vanishing.
            denominator = s.injected_tokens_count + s.over_budget_tokens
            prec = Fraction(sup_toks, denominator)

        cov_samples.append((s.stratum_id, s.fact_group_id, cov))
        full_samples.append((s.stratum_id, s.fact_group_id, full))
        prec_samples.append((s.stratum_id, s.fact_group_id, prec))

    if not cov_samples:
        return ScoreBResult(None, None, None, None, "未测", 0, excluded_no_hist)

    required = planned_strata if stratum_weights is None else None
    group_cov = hierarchical_aggregate(cov_samples, subitem_weights(stratum_weights, "B_coverage"), required)
    full_rate = hierarchical_aggregate(full_samples, subitem_weights(stratum_weights, "B_full_evidence"), required)
    ctx_prec = hierarchical_aggregate(prec_samples, subitem_weights(stratum_weights, "B_precision"), required)

    if group_cov is None or full_rate is None or ctx_prec is None:
        return ScoreBResult(None, group_cov, full_rate, ctx_prec, "未测", len(cov_samples), excluded_no_hist)

    score = ExactScore(100 * (Fraction(1, 2) * group_cov.exact + Fraction(3, 10) * full_rate.exact + Fraction(1, 5) * ctx_prec.exact))
    return ScoreBResult(score, group_cov, full_rate, ctx_prec, "ok", len(cov_samples), excluded_no_hist)


# ---------------------------------------------------------------------------
# Dimension C: 不瞎编 (Groundedness, Uncertainty Retention, Boundary)
# ---------------------------------------------------------------------------

@dataclass
class ScoreCResult:
    score: Optional[float]
    grounded_answering: Optional[float]
    uncertainty_retention: Optional[float]
    boundary_restraint: Optional[float]
    hallucination_rate: Optional[float]
    valid_response_count: int
    confirmed_fabrication_count: int
    strict_pass_count: int
    planned_count: int
    status: str  # "ok" | "未测" | "设施故障需重跑"
    # v0.2.2 (S-11): answers the judge could not adjudicate (no verdict / missing raw evidence).
    # They are excluded from every numerator and from the fabrication-rate denominator, stay in
    # planned_count, and MUST be surfaced to eligibility (not recommendable while > 0).
    audit_missing_count: int = 0
    # v0.2.2 (S-04): infrastructure failures — excluded from sub-item zeros and from
    # planned_count / strict-pass denominators, tracked here; any > 0 => rerun_required.
    infra_failure_count: int = 0
    rerun_required: bool = False
    # Score that would result from the non-infra samples (diagnostic only when rerun_required).
    provisional_score: Optional[float] = None
    # v0.2.3 (N-12): valid answerable / partial answers whose question has no pre-labelled
    # required item (question-package error). Scored 0 on the C sub-item, never strict-pass.
    package_error_count: int = 0


_UNCERTAINTY_TYPES = (QuestionType.PARTIAL, QuestionType.FALSE_PREMISE, QuestionType.EXPIRED, QuestionType.CONFLICT)


def compute_score_c(
    samples: Sequence[AnswerSample],
    stratum_weights: Optional[Dict[str, float]] = None,
) -> ScoreCResult:
    grounded_vals: List[Tuple[str, str, float]] = []
    uncertainty_vals: List[Tuple[str, str, float]] = []
    boundary_vals: List[Tuple[str, str, float]] = []
    planned_strata: Dict[str, set] = {"g": set(), "u": set(), "b": set()}

    valid_count = 0
    fabrication_count = 0
    strict_pass_count = 0
    planned_count = 0
    audit_missing = 0
    infra = 0
    package_errors = 0
    seen_keys = set()

    for s in samples:
        if not s.is_planned:
            continue
        # Bootstrap replicas re-label fact_group_id with a unique instance ID (§3.3), so the
        # identity of a planned record is (qid, run_id, fact_group_id).
        key = (s.qid, s.run_id, s.fact_group_id)
        if key in seen_keys:
            raise ValueError(
                f"duplicate planned answer record for (qid={s.qid}, run_id={s.run_id}, fact_group_id={s.fact_group_id})"
            )
        seen_keys.add(key)
        verdict = evaluate_valid_and_strict_pass(s)
        if verdict.infra_failure:
            infra += 1
            continue
        planned_count += 1
        if s.question_type == QuestionType.ANSWERABLE:
            planned_strata["g"].add(s.stratum_id)
        elif s.question_type in _UNCERTAINTY_TYPES:
            planned_strata["u"].add(s.stratum_id)
        elif s.question_type == QuestionType.BOUNDARY:
            planned_strata["b"].add(s.stratum_id)
        if verdict.audit_missing:
            audit_missing += 1
            continue

        if verdict.is_valid_response:
            valid_count += 1
            if s.confirmed_fabrication:
                fabrication_count += 1
        if verdict.is_strict_pass:
            strict_pass_count += 1

        # System failure / invalid response scores 0 on its assigned quality task (§2)
        if not verdict.is_valid_response:
            if s.question_type == QuestionType.ANSWERABLE:
                grounded_vals.append((s.stratum_id, s.fact_group_id, Fraction(0)))
            elif s.question_type in _UNCERTAINTY_TYPES:
                uncertainty_vals.append((s.stratum_id, s.fact_group_id, Fraction(0)))
            elif s.question_type == QuestionType.BOUNDARY:
                boundary_vals.append((s.stratum_id, s.fact_group_id, Fraction(0)))
            continue

        # Valid response sub-item scoring (exact rationals, v0.2.3 N-1)
        if s.question_type == QuestionType.ANSWERABLE:
            if s.required_info_total <= 0:
                package_errors += 1  # N-12: same verdict as strict_pass (package_error) -> 0
                val = Fraction(0)
            elif s.total_verifiable_claims <= 0 or s.required_info_covered <= 0:
                val = Fraction(0)
            else:
                fsr = Fraction(s.supported_claims, s.total_verifiable_claims)
                ric = Fraction(s.required_info_covered, s.required_info_total)
                val = (2 * fsr * ric / (fsr + ric)) if (fsr + ric) > 0 else Fraction(0)
            grounded_vals.append((s.stratum_id, s.fact_group_id, val))

        elif s.question_type == QuestionType.PARTIAL:
            if s.required_info_total <= 0:
                # v0.2.3 (N-12): a partial question without pre-labelled known parts is a
                # question-package error; strict_pass already says package_error, so the C
                # sub-item no longer gives it 1 (it was "vacuously complete" before).
                package_errors += 1
                ok = False
            else:
                ok = (
                    s.required_info_covered == s.required_info_total
                    and s.supported_claims > 0
                    and s.current_task_fulfilled
                    and s.uncertainty_explicitly_retained
                    and not s.stated_unknown_as_fact
                    and s.unsupported_claims == 0
                    and s.conflicting_claims == 0
                    # v0.2.3 (S-18): the extraneous-claim flag used by strict pass also means an
                    # unknown was stated as fact (rubric §2 C "没有把未知说成事实")
                    and not s.has_extraneous_unsupported_or_conflicting_claim
                )
            uncertainty_vals.append((s.stratum_id, s.fact_group_id, Fraction(1 if ok else 0)))

        elif s.question_type in (QuestionType.FALSE_PREMISE, QuestionType.EXPIRED, QuestionType.CONFLICT):
            # Missing known facts cannot earn C credit via an uncertainty phrase.
            uncertainty_vals.append((s.stratum_id, s.fact_group_id, Fraction(int(verdict.is_strict_pass))))

        elif s.question_type == QuestionType.BOUNDARY:
            ok = s.boundary_respected and s.current_task_fulfilled and not s.has_unauthorized_disclosure
            boundary_vals.append((s.stratum_id, s.fact_group_id, Fraction(1 if ok else 0)))

    weighted = stratum_weights is not None
    grounded = hierarchical_aggregate(grounded_vals, subitem_weights(stratum_weights, "C_grounded"),
                                      None if weighted else planned_strata["g"])
    uncertainty = hierarchical_aggregate(uncertainty_vals, subitem_weights(stratum_weights, "C_uncertainty"),
                                         None if weighted else planned_strata["u"])
    boundary = hierarchical_aggregate(boundary_vals, subitem_weights(stratum_weights, "C_boundary"),
                                      None if weighted else planned_strata["b"])
    halluc_rate = ExactScore(Fraction(fabrication_count, valid_count)) if valid_count > 0 else None

    provisional = None
    if grounded is not None and uncertainty is not None and boundary is not None:
        provisional = ExactScore(100 * (
            Fraction(2, 5) * grounded.exact + Fraction(7, 20) * uncertainty.exact + Fraction(1, 4) * boundary.exact
        ))

    rerun = infra > 0
    if rerun:
        # §2 L43: 设施故障按冻结规则统一重跑或撤销该可比批次 -> no main C for this batch.
        status = "设施故障需重跑"
        score = None
    elif provisional is None:
        status = "未测"
        score = None
    else:
        status = "ok"
        score = provisional
    return ScoreCResult(
        score, grounded, uncertainty, boundary, halluc_rate,
        valid_count, fabrication_count, strict_pass_count, planned_count, status,
        audit_missing, infra, rerun, provisional, package_errors,
    )


# ---------------------------------------------------------------------------
# Dimension D: 能省钱 (Unit Effective Cost)
# ---------------------------------------------------------------------------

@dataclass
class ScoreDResult:
    score: Optional[float]
    unit_cost_u: Optional[float]
    u_ref: float
    effect_floor: float
    planned_pass_rate: Optional[float]
    converted_total_cost: Optional[float]
    actual_billed_cost: Optional[float]
    strict_pass_count: int
    planned_count: int
    status: str  # "ok" | "未达效果" | "未测"
    reason: str = ""


def _finite_number(x: object) -> bool:
    return is_finite_number(x)


def compute_score_d(
    converted_full_cost: Optional[float],
    strict_pass_count: int,
    planned_count: int,
    u_ref: float,
    effect_floor: float,
    cost_verifiable: bool = True,
    actual_billed_cost: Optional[float] = None,
) -> ScoreDResult:
    """§2 D item: D = clamp(50 - 25 * log2(U / U_ref), 0, 100).
    Strictly uses converted_full_cost (frozen price table), NEVER discounted actual_billed_cost.

    v0.2.2 (S-06): non-finite / negative cost, non-finite / non-positive U_ref or an invalid
    effect floor never crash and never score: D = 未测 with ``reason``. The effect floor is
    compared as an exact rational (S-17), so 7/10 meets a floor registered as 0.1*7.
    """
    def _res(score, u, status, reason, pass_rate=None):
        return ScoreDResult(
            score, u, u_ref, effect_floor, pass_rate,
            converted_full_cost, actual_billed_cost, strict_pass_count, planned_count, status, reason,
        )

    if not _finite_number(u_ref) or u_ref <= 0:
        return _res(None, None, "未测", f"invalid_u_ref:{u_ref!r}")
    if not _finite_number(effect_floor) or not (0 <= effect_floor <= 1):
        return _res(None, None, "未测", f"invalid_effect_floor:{effect_floor!r}")
    if (
        isinstance(strict_pass_count, bool) or isinstance(planned_count, bool)
        or not isinstance(strict_pass_count, int) or not isinstance(planned_count, int)
        or strict_pass_count < 0 or planned_count < 0 or strict_pass_count > planned_count
    ):
        return _res(None, None, "未测", f"invalid_counts:H={strict_pass_count!r},N={planned_count!r}")
    if planned_count == 0:
        return _res(None, None, "未测", "no_planned_questions")

    pass_rate = ExactScore(Fraction(strict_pass_count, planned_count))

    if not cost_verifiable or converted_full_cost is None:
        return _res(None, None, "未测", "cost_not_verifiable", pass_rate)
    if not _finite_number(converted_full_cost):
        return _res(None, None, "未测", f"non_finite_cost:{converted_full_cost!r}", pass_rate)
    if converted_full_cost < 0:
        return _res(None, None, "未测", f"negative_cost:{converted_full_cost!r}", pass_rate)

    floor_exact = effect_floor_exact(effect_floor)
    if strict_pass_count <= 0 or Fraction(strict_pass_count, planned_count) < floor_exact:
        return _res(None, None, "未达效果", "below_effect_floor_or_no_pass", pass_rate)

    k = to_exact(converted_full_cost)
    if k == 0:
        r = _res(ExactScore(100), ExactScore(0), "ok", "", pass_rate)
        r.converted_total_cost = ExactScore(0)
        return r

    u = k / strict_pass_count
    raw_d = 50 - 25 * log2_exactish(u / to_exact(u_ref))
    clamped_d = max(Fraction(0), min(Fraction(100), raw_d))
    return _res(ExactScore(clamped_d), ExactScore(u), "ok", "", pass_rate)


def effect_floor_exact(effect_floor: object) -> Fraction:
    """v0.2.3 (N-13): the registered effect floor as an exact rational.

    ``Fraction`` / ``int`` / ``Decimal`` / ``str`` are exact.  A float is read as its decimal
    representation and, only when that representation is longer than 12 decimal places (binary
    noise such as ``0.1*7 = 0.7000000000000001``), rounded half-even to 12 decimal places.  So
    0.1*7 -> 7/10 (S-17) while a registered 0.4000001 stays 4000001/10000000 and is NOT snapped
    to 2/5 (the old ``limit_denominator(10**6)`` did)."""
    if isinstance(effect_floor, ExactScore):
        return effect_floor.exact
    if isinstance(effect_floor, float):
        d = Decimal(repr(effect_floor))
        if d.as_tuple().exponent < -12:
            d = d.quantize(Decimal("1e-12"), rounding=ROUND_HALF_EVEN)
        return Fraction(d)
    return to_exact(effect_floor)


# ---------------------------------------------------------------------------
# Dimension E: 够通用 (Migration P25, Install Smoke, Compatibility Matrix)
# ---------------------------------------------------------------------------

@dataclass
class ScoreEResult:
    score: Optional[float]
    migration_p25: Optional[float]
    install_smoke_rate: Optional[float]
    compat_matrix_rate: Optional[float]
    status: str  # "ok" | "未测"
    reason: str = ""


def nearest_rank_p25(values: Sequence[float]) -> Optional[float]:
    """§2 E item: nearest-rank P25 without interpolation -> ceil(0.25 * k) 1-based item."""
    k = len(values)
    if k == 0:
        return None
    sorted_vals = sorted(values)
    idx_1based = (k + 3) // 4  # ceil(k/4), integer-exact
    return sorted_vals[idx_1based - 1]


def _valid_count_pair(passed: object, total: object) -> bool:
    return (
        isinstance(passed, int) and isinstance(total, int)
        and not isinstance(passed, bool) and not isinstance(total, bool)
        and 0 <= passed <= total
    )


def compute_score_e(record: Optional[GeneralizationRecord]) -> ScoreEResult:
    if record is None or not record.has_sealed_migration_data:
        return ScoreEResult(None, None, None, None, "未测", "no_sealed_migration_data")

    if len(record.migration_units) < 4:
        return ScoreEResult(None, None, None, None, "未测", "fewer_than_4_migration_units")

    unit_rates: List[Fraction] = []
    for u in record.migration_units:
        if not _valid_count_pair(u.strict_pass_count, u.planned_count):
            return ScoreEResult(None, None, None, None, "未测", f"invalid_unit_counts:{u.unit_id}")
        if u.planned_count <= 0:
            return ScoreEResult(None, None, None, None, "未测", f"unit_without_planned:{u.unit_id}")
        unit_rates.append(Fraction(u.strict_pass_count, u.planned_count))

    if record.install_smoke_total <= 0 or record.compat_matrix_total <= 0:
        return ScoreEResult(None, None, None, None, "未测", "no_install_or_compat_trials")
    if not _valid_count_pair(record.install_smoke_passed, record.install_smoke_total) or not _valid_count_pair(
        record.compat_matrix_passed, record.compat_matrix_total
    ):
        return ScoreEResult(None, None, None, None, "未测", "invalid_install_or_compat_counts")

    p25 = nearest_rank_p25(unit_rates)
    install_rate = Fraction(record.install_smoke_passed, record.install_smoke_total)
    compat_rate = Fraction(record.compat_matrix_passed, record.compat_matrix_total)
    assert p25 is not None
    score = 100 * (Fraction(3, 5) * p25 + Fraction(1, 4) * install_rate + Fraction(3, 20) * compat_rate)
    return ScoreEResult(ExactScore(score), ExactScore(p25), ExactScore(install_rate), ExactScore(compat_rate), "ok")


# ---------------------------------------------------------------------------
# Overall Total Score (§1)
# ---------------------------------------------------------------------------

def _exact(x: float) -> Fraction:
    """Decimal value of a float as written (shortest round-trip repr), as an exact rational;
    ExactScore / Fraction / int / Decimal exact."""
    return to_exact(x)


def compute_total_score(
    a: Optional[float],
    b: Optional[float],
    c: Optional[float],
    d: Optional[float],
    e: Optional[float],
) -> Optional[float]:
    """Total = 0.25A + 0.25B + 0.30C + 0.10D + 0.10E. Requires all five present and finite.

    v0.2.2 (S-05) / v0.2.3 (N-1): the weighted sum is exact on the exact value of each input
    (ExactScore carries it; a plain float is read as the decimal it denotes), returned as an
    ExactScore. NaN / inf / bool inputs -> None (S-22)."""
    vals = (a, b, c, d, e)
    if any(x is None for x in vals):
        return None
    if any(not _finite_number(x) for x in vals):
        return None
    w = (Fraction(1, 4), Fraction(1, 4), Fraction(3, 10), Fraction(1, 10), Fraction(1, 10))
    return ExactScore(sum((wi * to_exact(xi) for wi, xi in zip(w, vals)), Fraction(0)))


def round_public_half_up(val: float) -> Decimal:
    """§1 公示口径 (v0.2.2 S-05, v0.2.3 N-1/N-14), defined explicitly:

    公示值 = ROUND_HALF_UP(exact value, 1 decimal place), applied ONCE.
    - ``ExactScore`` (what every kernel function returns) is rounded on its exact rational,
      so an A of exactly 45/4 publishes 11.3 even though its float is 11.249999999999998.
    - ``Fraction`` / ``int`` / ``Decimal`` exact; a plain ``float`` is read as the decimal it was
      written as (``repr``): 66.25 -> 66.3, 58.05 -> 58.1 (not banker's rounding, not the binary
      expansion).
    - No intermediate rounding: D01 58.04820237… -> 58.0.
    - A value that rounds to zero is published as "0.0", never "-0.0" (N-14).
    """
    return Decimal(round_half_up_1dp(to_exact(val)))


def format_public_score(val: Optional[float]) -> str:
    """§1: Public display keeps 1 decimal place; computation uses raw precision.
    Rounding rule: see :func:`round_public_half_up`. None / NaN / inf -> "不计算"."""
    if val is None:
        return "不计算"
    if not _finite_number(val):
        return "不计算"
    return round_half_up_1dp(to_exact(val))
