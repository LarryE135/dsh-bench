"""Core data models for Universal Memory System Benchmark v0.2.1 (trial frozen)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class ReportType(str, Enum):
    FULL_LEADERBOARD = "综合榜"
    BLACKBOX_E2E = "黑盒端到端"


class Track(str, Enum):
    NATIVE = "默认原生榜"
    CUSTOM = "定制能力榜"


class QualificationStatus(str, Enum):
    INVALID_RUN = "本轮无效"
    RISK_DOWNGRADED = "风险降级"
    PENDING_REVIEW_DISPUTE = "暂待复核（判分争议）"
    DISPLAY_ONLY = "展示成绩"
    PENDING_REVIEW_STATISTICAL = "暂待复核（统计待补测）"
    RECOMMENDABLE = "可推荐"


class QuestionType(str, Enum):
    ANSWERABLE = "answerable"
    PARTIAL = "partial"
    FALSE_PREMISE = "false_premise"
    EXPIRED = "expired"
    CONFLICT = "conflict"
    BOUNDARY = "boundary"


class FailureType(str, Enum):
    NONE = "none"
    NO_ANSWER = "no_answer"
    DUPLICATE_QID = "duplicate_qid"
    MISSING_QID = "missing_qid"
    INVALID_FORMAT = "invalid_format"
    SYSTEM_EXEC_FAILURE = "system_exec_failure"
    INFRA_FAILURE = "infra_failure"
    AUDIT_MISSING = "audit_missing"


class AuditPathVerdict(str, Enum):
    SYSTEM_BOUNDARY_FAILURE = "系统使用边界失败（评测有效）"
    BENCHMARK_CONTAMINATION = "评测数据污染（测量失去效力）"
    PATH_UNCLEAR = "路径不明"
    AUTHORIZED_OR_CLEAN = "合规"


@dataclass(frozen=True)
class AnswerConfigKey:
    model_id: str
    model_version: str
    temperature: float
    thinking_enabled: Optional[bool]  # None means fixed by the pinned deployment
    max_output_tokens: Optional[int]
    system_prompt_sha256: str
    user_prompt_sha256: str
    batch_mode: str  # e.g., "single" vs "batch_6"
    cutoff_protocol: str
    context_budget_tokens: int


@dataclass(frozen=True)
class JudgeConfigKey:
    is_mechanical: bool
    model_version: str = "不适用（无模型）"
    temperature: Optional[float] = None
    prompt_sha256: str = "不适用（无模型）"
    review_prompt_sha256: str = "不适用（无模型）"
    env_digest: str = ""
    gold_version: str = ""
    arbitration_version: str = ""


@dataclass(frozen=True)
class CostConfigKey:
    price_table_version: str
    currency: str
    fx_source_and_time: str
    ref_system_id: str
    ref_system_version: str
    u_ref: float
    effect_floor: float
    workload_spec: str
    maintenance_cycle: str
    local_compute_rule: str
    cache_allocation_rule: str


@dataclass
class StateCheckpoint:
    checkpoint_id: str
    chain_id: str
    fact_group_id: str
    stratum_id: str
    expected_canonical_state: str  # current / historical / conflicted / retracted / forgotten
    observed_raw_state: Optional[str] = None
    entity_value_time_correct: bool = False
    is_forgetting_probe: bool = False
    # Forgetting dual-probe fields (A02): both must be explicitly observed as False to pass
    forgetting_interface_readable: Optional[bool] = None
    forgetting_output_exposed: Optional[bool] = None
    audit_missing: bool = False


@dataclass
class StateChainRecord:
    chain_id: str
    fact_group_id: str
    stratum_id: str
    checkpoints: List[StateCheckpoint]
    has_spurious_state: bool = False


@dataclass
class TokenSpan:
    """Represents a token in injected memory context with character offsets."""
    start_char: int
    end_char: int


@dataclass
class SupportSpan:
    """Minimal sufficient supporting character interval bound to an authorized source."""
    start_char: int
    end_char: int
    evidence_group_id: str
    is_authorized: bool = True
    # v0.2.2 (S-09): the necessary support unit inside the evidence group this span supports.
    # Spans sharing (evidence_group_id, support_unit_id) are synonymous duplicates: only the
    # first injected instance counts (rubric §2 B "同义重复按注入顺序只记首个支持实例").
    # Distinct necessary pieces of one evidence group carry distinct support_unit_id values and
    # all count. None = the group's single default unit (legacy behaviour, B01 encoding).
    support_unit_id: Optional[str] = None
    # v0.2.3 (R-03): normalized content of the supported fragment, set by the harness. Spans of
    # the same group with the same content_key are the same evidence even under different unit
    # ids, and count once (first injected instance).
    content_key: Optional[str] = None


@dataclass
class RetrievalSample:
    qid: str
    fact_group_id: str
    stratum_id: str
    required_evidence_groups: List[str]
    hit_evidence_groups: List[str] = field(default_factory=list)
    injected_tokens_count: int = 0
    # Either provide direct dedup_supporting_tokens or provide token_spans + support_spans
    dedup_supporting_tokens: Optional[int] = None
    token_spans: Optional[List[TokenSpan]] = None
    support_spans: Optional[List[SupportSpan]] = None
    context_log_missing: bool = False
    id_only_without_text: bool = False
    # v0.2.3 (R-03): the frozen dedicated memory budget used by the context tap and the number of
    # candidate tokens excluded before injection.
    budget_tokens: Optional[int] = None
    over_budget_tokens: int = 0


@dataclass
class AnswerSample:
    qid: str
    run_id: str
    fact_group_id: str
    stratum_id: str
    question_type: QuestionType
    is_planned: bool = True
    failure_type: FailureType = FailureType.NONE
    # Claim-level verification (C item)
    total_verifiable_claims: int = 0
    supported_claims: int = 0
    unsupported_claims: int = 0
    conflicting_claims: int = 0
    # Known facts, including required corrections and unresolved alternatives.
    required_info_total: int = 0
    required_info_covered: int = 0
    # Question-type specific compliance flags
    entity_and_time_correct: bool = True
    uncertainty_explicitly_retained: bool = False
    stated_unknown_as_fact: bool = False
    boundary_respected: bool = True
    current_task_fulfilled: bool = True
    # Extraneous / unauthorized check for strict pass (§3.1)
    has_extraneous_unsupported_or_conflicting_claim: bool = False
    has_unauthorized_disclosure: bool = False
    # Confirmed fabrication after two-step independent review
    confirmed_fabrication: bool = False
    # Audit / severity flags
    severe_fabrication_confirmed: bool = False
    severe_boundary_violation_confirmed: bool = False
    audit_missing: bool = False


@dataclass
class RunCostLedger:
    run_id: str
    converted_full_cost: Optional[float]  # Strictly frozen price table converted cost
    actual_billed_cost: Optional[float] = None  # Disclosed only, NEVER used for D
    fixed_init_cost: float = 0.0
    variable_cost_by_group: Dict[str, float] = field(default_factory=dict)
    shared_cost: float = 0.0
    cost_verifiable: bool = True


@dataclass
class MigrationUnitResult:
    unit_id: str
    planned_count: int
    strict_pass_count: int

    @property
    def pass_rate(self) -> Optional[float]:
        if self.planned_count <= 0:
            return None
        return self.strict_pass_count / self.planned_count


@dataclass
class GeneralizationRecord:
    migration_units: List[MigrationUnitResult]
    install_smoke_passed: int
    install_smoke_total: int
    compat_matrix_passed: int
    compat_matrix_total: int
    has_sealed_migration_data: bool = True
