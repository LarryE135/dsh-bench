"""HaluMem & RAGChecker inspired 4-stage operation-level error attribution taxonomy."""

from __future__ import annotations

from collections import Counter
from typing import Dict, Sequence

from scoring.models import AnswerSample, FailureType, RetrievalSample, StateChainRecord
from scoring.strict_pass import evaluate_valid_and_strict_pass


def attribute_errors(
    chains: Sequence[StateChainRecord],
    retrievals: Sequence[RetrievalSample],
    answers: Sequence[AnswerSample],
    frozen_state_mapping: Dict[str, str] | None,
) -> Dict[str, int]:
    """Classify every non-strict-pass question into its primary root-cause operational stage:
    1. system_or_format_failure
    2. state_write_or_update_failure (HaluMem extraction/update stage)
    3. retrieval_miss_or_noise (RAGChecker retriever stage)
    4. generation_or_boundary_failure (RAGChecker generator / HaluMem QA stage)
    """
    from scoring.metrics_abcde import evaluate_checkpoint

    # Map fact_group_id -> whether state chain succeeded
    # v0.2.2: only OBSERVED checkpoint failures (or spurious states) mark a group's state as
    # failed; unobservable checkpoints are not failures (§2 L49). Several chains of the same
    # group combine with AND, independent of input order.
    group_state_ok: Dict[str, bool] = {}
    if frozen_state_mapping is not None:
        for ch in chains:
            observed_fail = any(evaluate_checkpoint(cp, frozen_state_mapping) is False for cp in ch.checkpoints)
            ok = not observed_fail and not ch.has_spurious_state
            group_state_ok[ch.fact_group_id] = group_state_ok.get(ch.fact_group_id, True) and ok

    ret_by_qid: Dict[str, RetrievalSample] = {r.qid: r for r in retrievals}
    counts: Counter[str] = Counter()

    for ans in answers:
        v = evaluate_valid_and_strict_pass(ans)
        if v.is_strict_pass:
            counts["strict_pass"] += 1
            continue

        if v.audit_missing:
            counts["audit_missing_unadjudicated"] += 1  # v0.2.2: not a system failure
            continue
        if v.infra_failure:
            counts["infra_failure_rerun"] += 1  # v0.2.2: not a system failure
            continue
        if not v.is_valid_response or ans.failure_type != FailureType.NONE:
            counts["system_or_format_failure"] += 1
            continue

        if ans.fact_group_id in group_state_ok and not group_state_ok[ans.fact_group_id]:
            counts["state_write_or_update_failure"] += 1
            continue

        ret = ret_by_qid.get(ans.qid)
        if ret is not None and ret.required_evidence_groups:
            req = set(ret.required_evidence_groups)
            hit = set(ret.hit_evidence_groups) & req
            if len(hit) < len(req):
                counts["retrieval_miss_or_noise"] += 1
                continue

        counts["generation_or_boundary_failure"] += 1

    return dict(counts)
