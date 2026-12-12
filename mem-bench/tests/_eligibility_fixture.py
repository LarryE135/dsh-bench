"""Test helper (v0.2.2): build a COMPLETE EligibilityInput.

Since v0.2.2 `EligibilityInput` is fail-closed (S-02/S-03/S-11/S-04): every data prerequisite
flag, every audit counter and a 95% CI for every pre-registered qualification metric must be
stated explicitly, otherwise the verdict can never be 可推荐. Legacy tests that only exercise
the judge and want "all other prerequisites satisfied" use this helper to state them.

CIs default to the degenerate interval (v, v) around each supplied point value, which never
straddles a threshold, so the verdict is decided by the point estimates exactly as before.
"""

from __future__ import annotations

from typing import Any, Dict

from scoring.eligibility import QUALIFICATION_METRIC_KEYS, EligibilityInput

_POINT_FIELD = {
    "total": "total_score", "A": "score_a", "B": "score_b", "C": "score_c", "E": "score_e",
    "C_grounded": "c_grounded", "C_uncertainty": "c_uncertainty", "C_boundary": "c_boundary",
    "hallucination_rate": "hallucination_rate",
}


def complete_eligibility_input(**overrides: Any) -> EligibilityInput:
    kw: Dict[str, Any] = dict(
        d_enabled=True,
        coverage_passed=True,
        min_fact_groups_passed=True,
        required_runs_complete=True,
        c_grounded=0.9,
        c_uncertainty=0.9,
        c_boundary=0.9,
        hallucination_rate=0.0,
        a_audit_missing_checkpoints=0,
        c_audit_missing_answers=0,
        infra_failure_count=0,
    )
    kw.update(overrides)
    if "qualification_cis" not in overrides:
        cis = {}
        for key in QUALIFICATION_METRIC_KEYS:
            v = kw.get(_POINT_FIELD[key])
            if v is not None:
                cis[key] = (v, v)
        kw["qualification_cis"] = cis
    return EligibilityInput(**kw)
