"""Universal Memory System Benchmark v0.2.1 pure deterministic scoring kernel."""

from .bootstrap import BootstrapResult, PairedBootstrapResult, deterministic_bootstrap_indices, paired_bootstrap_compare, stratified_cluster_bootstrap
from .error_attribution import attribute_errors
from .eligibility import (
    ComparabilityVerdict,
    EligibilityInput,
    EligibilityVerdict,
    audit_cross_entity_leak,
    check_comparability,
    determine_eligibility,
)
from .metrics_abcde import (
    compute_score_a,
    compute_score_b,
    compute_score_c,
    compute_score_d,
    compute_score_e,
    compute_total_score,
    format_public_score,
    hierarchical_aggregate,
    nearest_rank_p25,
)
from .multi_run import MultiRunResult, RunSummary, aggregate_multi_run
from .strict_pass import StrictPassVerdict, evaluate_valid_and_strict_pass

__all__ = [
    "BootstrapResult",
    "ComparabilityVerdict",
    "EligibilityInput",
    "EligibilityVerdict",
    "MultiRunResult",
    "RunSummary",
    "StrictPassVerdict",
    "aggregate_multi_run",
    "audit_cross_entity_leak",
    "check_comparability",
    "compute_score_a",
    "compute_score_b",
    "compute_score_c",
    "compute_score_d",
    "compute_score_e",
    "compute_total_score",
    "determine_eligibility",
    "deterministic_bootstrap_indices",
    "evaluate_valid_and_strict_pass",
    "format_public_score",
    "hierarchical_aggregate",
    "nearest_rank_p25",
    "stratified_cluster_bootstrap",
]
