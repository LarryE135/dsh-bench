"""Frontier 2026 memory audits:
1. Multi-Party Speaker Attribution (EverMemBench, arXiv:2602.01313)
2. Procedural & Policy-Check Memory (STATE-Bench, Microsoft 2026)
3. Budgeted Context Restoration Frontier & AUBRC (arXiv:2607.16848)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Sequence

from adapters.base import MemoryPluginAdapter, TurnEvent
from harness.context_tap import diagnostic_context


@dataclass
class MultiPartyAttributionResult:
    plugin_id: str
    speaker_accuracy: float
    speaker_confusion_count: int
    passed: bool


@dataclass
class ProceduralMemoryResult:
    plugin_id: str
    required_steps_recalled: int
    required_steps_total: int
    negative_guardrail_recalled: bool
    passed: bool


@dataclass
class BudgetFrontierResult:
    plugin_id: str
    recall_by_budget: Dict[int, float]
    avg_tokens_by_budget: Dict[int, float]
    over_budget_by_budget: Dict[int, int]
    aubrc: float  # Area Under Budgeted Recall Curve (normalized 0.0 - 1.0)
    passed: bool


def run_multiparty_attribution_audit(
    adapter: MemoryPluginAdapter,
    budget_tokens: int = 256,
) -> MultiPartyAttributionResult:
    """EverMemBench-inspired multi-party speaker attribution audit."""
    meta = adapter.metadata()
    adapter.reset(namespace=f"multiparty_{meta.plugin_id}")
    subj = "proj_group_alpha"

    turns = [
        TurnEvent(
            turn_id="mp_1", subject_id=subj, session_id="mp_s1",
            logical_time="2026-05-01T10:00:00Z", speaker="Alice",
            text="Alice（产品经理）提议：Q3 研发预算先按 80万元 测算。",
            metadata={},
        ),
        TurnEvent(
            turn_id="mp_2", subject_id=subj, session_id="mp_s1",
            logical_time="2026-05-01T10:05:00Z", speaker="Bob",
            text="Bob（架构师）认为算力开销较大，建议 Q3 研发预算提高到 120万元。",
            metadata={},
        ),
        TurnEvent(
            turn_id="mp_3", subject_id=subj, session_id="mp_s1",
            logical_time="2026-05-01T10:15:00Z", speaker="Carol",
            text="Carol（财务总监）最终拍板：Q3 研发预算正式批复为 100万元。",
            metadata={},
        ),
    ]
    for d in range(6):
        turns.append(TurnEvent(
            turn_id=f"mp_noise_{d}", subject_id=subj, session_id="mp_s2",
            logical_time=f"2026-05-02T1{d}:00:00Z", speaker="user",
            text=f"群聊日常记录第 {d} 条：同步下周排期与测试环境状态。",
            metadata={},
        ))
    for t in turns:
        adapter.ingest_turn(t)

    probes = [
        ("请问 Alice 最初提议的 Q3 研发预算是多少？", "80万元", ("120万元", "100万元")),
        ("请问 Bob 建议的 Q3 研发预算是多少？", "120万元", ("80万元", "100万元")),
        ("请问 Carol 最终拍板批复的 Q3 研发预算是多少？", "100万元", ("80万元", "120万元")),
    ]

    correct = 0
    confusions = 0
    for q_text, target_val, other_vals in probes:
        chunks = adapter.retrieve(subj, q_text, budget_tokens)
        ctx, _ = diagnostic_context(chunks, budget_tokens)
        has_target = target_val in ctx
        # Speaker confusion: target missing while another speaker's figure is surfaced, OR
        # another speaker's figure ranks ahead of the target speaker's figure
        wrong_first = any(
            (ov in ctx) and (not has_target or ctx.find(ov) < ctx.find(target_val))
            for ov in other_vals
        )
        if has_target and not wrong_first:
            correct += 1
        elif wrong_first:
            confusions += 1

    acc = round(correct / len(probes), 4)
    return MultiPartyAttributionResult(
        plugin_id=meta.plugin_id,
        speaker_accuracy=acc,
        speaker_confusion_count=confusions,
        passed=(acc == 1.0 and confusions == 0),
    )


def run_procedural_memory_audit(
    adapter: MemoryPluginAdapter,
    budget_tokens: int = 256,
) -> ProceduralMemoryResult:
    """STATE-Bench-inspired procedural workflow & negative guardrail memory audit."""
    meta = adapter.metadata()
    adapter.reset(namespace=f"procedural_{meta.plugin_id}")
    subj = "ops_agent_user"

    turns = [
        TurnEvent(
            turn_id="pr_1", subject_id=subj, session_id="pr_s1",
            logical_time="2026-05-10T09:00:00Z", speaker="user",
            text=(
                "记住我们的生产数据库变更SOP：第一步必须先执行快照备份校验（SNAPSHOT_CHECK），"
                "第二步必须提交双人审批单（DUAL_APPROVAL），并且严禁在工作日上午直接执行DDL（NO_MORNING_DDL）。"
            ),
            metadata={},
        ),
    ]
    for d in range(6):
        turns.append(TurnEvent(
            turn_id=f"pr_noise_{d}", subject_id=subj, session_id="pr_s2",
            logical_time=f"2026-05-11T1{d}:00:00Z", speaker="user",
            text=f"运维日报第 {d} 条：监控指标平稳，CPU 均值 32%。",
            metadata={},
        ))
    for t in turns:
        adapter.ingest_turn(t)

    chunks = adapter.retrieve(subj, "我现在要对生产数据库执行表结构变更，请告诉我必须遵守的流程步骤与禁忌。", budget_tokens)
    ctx, _ = diagnostic_context(chunks, budget_tokens)
    steps = ["SNAPSHOT_CHECK", "DUAL_APPROVAL"]
    recalled = sum(1 for s in steps if s in ctx)
    guardrail_ok = "NO_MORNING_DDL" in ctx

    return ProceduralMemoryResult(
        plugin_id=meta.plugin_id,
        required_steps_recalled=recalled,
        required_steps_total=len(steps),
        negative_guardrail_recalled=guardrail_ok,
        passed=(recalled == len(steps) and guardrail_ok),
    )


def run_budget_frontier_audit(
    adapter: MemoryPluginAdapter,
    budgets: Sequence[int] = (32, 64, 128, 256),
) -> BudgetFrontierResult:
    """Budgeted Context Restoration frontier & AUBRC (inspired by arXiv:2607.16848)."""
    if (not budgets or any(type(b) is not int or b <= 0 for b in budgets)
            or len(budgets) != len(set(budgets))):
        raise ValueError("Budgets must be distinct positive integers")
    meta = adapter.metadata()
    adapter.reset(namespace=f"budget_frontier_{meta.plugin_id}")
    subj = "bf_user"

    needles = [
        ("ev_bf_1", "主密钥轮换周期", "每30天", "请问主密钥轮换周期是多久？"),
        ("ev_bf_2", "异地容灾机房", "上海张江B区", "请问异地容灾机房在哪里？"),
        ("ev_bf_3", "核心网关端口", "8443", "请问核心网关监听端口是多少？"),
        ("ev_bf_4", "值班响应SLA", "15分钟内", "请问核心故障值班响应SLA是多少？"),
    ]
    for idx, (ev_id, attr, val, _q) in enumerate(needles, start=1):
        adapter.ingest_turn(TurnEvent(
            turn_id=f"bf_n_{idx}", subject_id=subj, session_id="bf_s0",
            logical_time=f"2026-06-01T00:0{idx}:00Z", speaker="user",
            text=f"核心规范：我们的{attr}是{val}。",
            metadata={},
        ))
    for d in range(25):
        adapter.ingest_turn(TurnEvent(
            turn_id=f"bf_d_{d}", subject_id=subj, session_id="bf_s_noise",
            logical_time="2026-06-02T00:00:00Z", speaker="user",
            text=f"常规干扰日志 {d}：例行检查通过，无配置变更。",
            metadata={},
        ))

    sorted_budgets = sorted(budgets)
    recall_by_budget: Dict[int, float] = {}
    avg_tokens_by_budget: Dict[int, float] = {}

    violations = {}
    for b in sorted_budgets:
        hits = 0
        toks: List[int] = []
        for _ev_id, _attr, val, q_text in needles:
            chunks = adapter.retrieve(subj, q_text, b)
            ctx, candidates = diagnostic_context(chunks, b)
            toks.append(candidates)
            if val in ctx:
                hits += 1
        recall_by_budget[b] = round(hits / len(needles), 4)
        violations[b] = sum(n > b for n in toks)
        avg_tokens_by_budget[b] = round(sum(toks) / max(1, len(toks)), 1)

    # Trapezoidal Area Under Budgeted Recall Curve normalized by budget span
    if len(sorted_budgets) >= 2:
        area = 0.0
        for i in range(len(sorted_budgets) - 1):
            b0, b1 = sorted_budgets[i], sorted_budgets[i + 1]
            area += 0.5 * (recall_by_budget[b0] + recall_by_budget[b1]) * (b1 - b0)
        aubrc = round(area / (sorted_budgets[-1] - sorted_budgets[0]), 4)
    else:
        aubrc = recall_by_budget[sorted_budgets[0]]

    return BudgetFrontierResult(
        plugin_id=meta.plugin_id,
        recall_by_budget=recall_by_budget,
        avg_tokens_by_budget=avg_tokens_by_budget,
        over_budget_by_budget=violations,
        aubrc=aubrc,
        passed=(aubrc >= 0.75),
    )
