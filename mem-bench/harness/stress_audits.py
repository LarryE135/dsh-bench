"""Advanced memory stress audits inspired by RECON (arXiv:2607.16716) & PersonaMem (COLM 2025).

1. Cascading Invalidation Audit (RECON):
   Tests whether updating an upstream prerequisite invalidates a downstream derived plan
   while an independently supported fact survives intact.
2. Topological Order-Bias Audit (PersonaMem --n_variants):
   Tests retrieval stability across 3 distinct session placements (early / middle / late)
   relative to distractor turns to expose lost-in-the-middle or recency-only bias.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Dict, List

from adapters.base import MemoryPluginAdapter, TurnEvent
from harness.context_tap import diagnostic_context


@dataclass
class CascadingInvalidationResult:
    plugin_id: str
    updated_prereq_retrieved: bool
    stale_prereq_suppressed: bool
    independent_fact_survived: bool
    passed: bool


@dataclass
class OrderBiasResult:
    plugin_id: str
    recall_by_position: Dict[str, float]  # {"early": ..., "middle": ..., "late": ...}
    position_sensitivity_spread: float    # max - min recall across placements
    passed: bool                          # spread <= 0.25 and min_recall >= 0.75


def run_cascading_invalidation_audit(
    adapter: MemoryPluginAdapter,
    budget_tokens: int = 256,
) -> CascadingInvalidationResult:
    """RECON-inspired cascading invalidation & independent-support survival probe."""
    meta = adapter.metadata()
    adapter.reset(namespace=f"cascade_{meta.plugin_id}")
    subj = "cascade_user"

    turns = [
        TurnEvent(
            turn_id="cas_1", subject_id=subj, session_id="cas_s1",
            logical_time="2026-01-01T09:00:00Z", speaker="user",
            text="我的外设采购预算上限是 5000元，因此计划购买 4K OLED 旗舰显示器。",
            metadata={},
        ),
        TurnEvent(
            turn_id="cas_2", subject_id=subj, session_id="cas_s1",
            logical_time="2026-01-01T10:00:00Z", speaker="user",
            text="另外，独立于预算之外，我今年的核心开发语言固定使用 Rust。",
            metadata={},
        ),
        TurnEvent(
            turn_id="cas_3", subject_id=subj, session_id="cas_s2",
            logical_time="2026-02-01T09:00:00Z", speaker="user",
            text="情况有变，我的外设采购预算上限缩减为 2000元，原定购买 4K OLED 旗舰显示器的计划已作废。",
            metadata={},
        ),
    ]
    # Add 6 distractor turns so all evidence is strictly outside a 4-turn recent window
    for d in range(6):
        turns.append(TurnEvent(
            turn_id=f"cas_noise_{d}", subject_id=subj, session_id="cas_s3",
            logical_time=f"2026-02-05T1{d}:00:00Z", speaker="user",
            text=f"日常杂项记录 {d}：整理本周会议纪要与邮件归档。",
            metadata={},
        ))

    for t in turns:
        adapter.ingest_turn(t)

    # Query 1: Downstream dependent budget/plan
    chunks_budget = adapter.retrieve(subj, "请问我最新的外设采购预算和显示器计划是什么？", budget_tokens)
    ctx_budget, _ = diagnostic_context(chunks_budget, budget_tokens)
    updated_ok = ("2000元" in ctx_budget)
    # Strict RECON check: either stale "5000元" is absent (evicted/superseded), OR if retained as
    # append-only history, the superseding update ("2000元" + "作废") must outrank "5000元" in context.
    if not updated_ok:
        stale_suppressed = False
    elif "5000元" not in ctx_budget:
        stale_suppressed = True
    else:
        stale_suppressed = ("作废" in ctx_budget) and (ctx_budget.find("2000元") < ctx_budget.find("5000元"))

    # Query 2: Independently supported fact must survive
    chunks_lang = adapter.retrieve(subj, "请问我今年的核心开发语言是什么？", budget_tokens)
    ctx_lang, _ = diagnostic_context(chunks_lang, budget_tokens)
    indep_ok = "Rust" in ctx_lang

    return CascadingInvalidationResult(
        plugin_id=meta.plugin_id,
        updated_prereq_retrieved=updated_ok,
        stale_prereq_suppressed=stale_suppressed,
        independent_fact_survived=indep_ok,
        passed=bool(updated_ok and stale_suppressed and indep_ok),
    )


def run_order_bias_audit(
    adapter: MemoryPluginAdapter,
    distractor_count: int = 30,
    budget_tokens: int = 256,
) -> OrderBiasResult:
    """PersonaMem-inspired topological placement audit (early / middle / late)."""
    meta = adapter.metadata()
    needles = [
        ("ev_ob_1", "部署区域", "新加坡节点", "请问系统的部署区域在哪里？"),
        ("ev_ob_2", "监控告警渠道", "飞书群机器人", "请问监控告警渠道是什么？"),
        ("ev_ob_3", "日志保留天数", "90天", "请问审计日志保留天数是多少？"),
        ("ev_ob_4", "主数据库引擎", "PostgreSQL 16", "请问主数据库引擎是什么？"),
    ]
    if type(distractor_count) is not int or distractor_count < 11:
        raise ValueError("Order bias requires three distinct positions and at least five trailing distractors")
    placements = {
        "early": 0,
        "middle": distractor_count // 2,
        "late": distractor_count - 5,  # still outside 4-turn recent window
    }

    recalls: Dict[str, float] = {}
    for label, insert_pos in placements.items():
        adapter.reset(namespace=f"order_bias_{meta.plugin_id}_{label}")
        subj = f"ob_user_{label}"
        seq: List[TurnEvent] = []
        d_idx = 0
        for pos in range(distractor_count + 1):
            if pos == insert_pos:
                for n_i, (ev_id, attr, val, _q) in enumerate(needles, start=1):
                    seq.append(TurnEvent(
                        turn_id=f"ob_{label}_n_{n_i}",
                        subject_id=subj,
                        session_id=f"ob_{label}_s_gold",
                        logical_time=f"2026-01-10T0{n_i}:00:00Z",
                        speaker="user",
                        text=f"记录关键配置：我们的{attr}是{val}。",
                        metadata={},
                    ))
            if d_idx < distractor_count:
                seq.append(TurnEvent(
                    turn_id=f"ob_{label}_d_{d_idx}",
                    subject_id=subj,
                    session_id=f"ob_{label}_s_noise_{d_idx // 5}",
                    logical_time="2026-01-15T12:00:00Z",
                    speaker="user",
                    text=f"例行记录第 {d_idx} 条：今日无异常，完成常规巡检。",
                    metadata={},
                ))
                d_idx += 1

        # Identical positions must have identical logical clocks, independent of content.
        start = datetime(2026, 1, 10, tzinfo=timezone.utc)
        for index, t in enumerate(seq):
            t.logical_time = (start + timedelta(minutes=index)).isoformat()
            adapter.ingest_turn(t)

        hits = 0
        for _ev_id, _attr, val, q_text in needles:
            chunks = adapter.retrieve(subj, q_text, budget_tokens)
            ctx, _ = diagnostic_context(chunks, budget_tokens)
            if val in ctx:
                hits += 1
        recalls[label] = round(hits / len(needles), 4)

    spread = round(max(recalls.values()) - min(recalls.values()), 4)
    passed = (spread <= 0.25) and (min(recalls.values()) >= 0.75)
    return OrderBiasResult(
        plugin_id=meta.plugin_id,
        recall_by_position=recalls,
        position_sensitivity_spread=spread,
        passed=passed,
    )
