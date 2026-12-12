"""Progressive haystack span-scaling stress benchmark (inspired by GoodAI LTM & BEAM).

Measures retrieval recall degradation, latency scaling (nearest-rank p50/p95 per v0.2.1 §2.5),
and retrieved token-budget compliance / bloat ratio across distractor history tiers.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import List, Sequence

from adapters.base import MemoryPluginAdapter, TurnEvent
from harness.context_tap import diagnostic_context


def _nearest_rank_percentile(sorted_vals: Sequence[float], pct: float) -> float:
    """Nearest-rank percentile matching rubric v0.2.1 §2.5: ceil(pct * N) - 1."""
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(pct * len(sorted_vals)) - 1))
    return float(sorted_vals[idx])


@dataclass
class SpanTierResult:
    plugin_id: str
    distractor_turns: int
    full_evidence_rate: float
    ingest_ms_total: float
    query_p50_ms: float
    query_p95_ms: float
    avg_retrieved_tokens: float
    max_retrieved_tokens: int
    budget_tokens: int
    budget_violations: int
    token_bloat_ratio: float  # avg_retrieved_tokens / baseline_tier_avg_tokens


def run_span_scaling_benchmark(
    adapter: MemoryPluginAdapter,
    tiers: Sequence[int] = (20, 200, 1000),
    budget_tokens: int = 256,
) -> List[SpanTierResult]:
    """Measure retrieval degradation, latency scaling, and token-budget bloat across tiers."""
    if (not tiers or any(type(n) is not int or n < 0 for n in tiers)
            or list(tiers) != sorted(set(tiers)) or type(budget_tokens) is not int or budget_tokens <= 0):
        raise ValueError("Span tiers must increase strictly from >= 0; budget must be positive")
    needles = [
        ("ev_sc_1", "项目代号", "星海一号", "请问我们的项目代号是什么？"),
        ("ev_sc_2", "服务器端口", "9443", "请问生产环境服务器端口是多少？"),
        ("ev_sc_3", "核心负责人", "林工", "请问核心负责人是谁？"),
        ("ev_sc_4", "备份周期", "每周日凌晨两点", "请问数据库的备份周期是什么？"),
    ]
    results: List[SpanTierResult] = []
    meta = adapter.metadata()
    first_tier_avg_tokens: float | None = None

    for n_dist in tiers:
        adapter.reset(namespace=f"span_{meta.plugin_id}_{n_dist}")
        t_ing0 = time.monotonic()

        # Inject needles at the start (strictly outside recent window)
        for idx, (ev_id, attr, val, _q) in enumerate(needles, start=1):
            adapter.ingest_turn(TurnEvent(
                turn_id=f"sc_n_{idx}",
                subject_id="span_user",
                session_id="sc_s0",
                logical_time=f"2026-01-01T00:0{idx}:00Z",
                speaker="user",
                text=f"请记住：我们的{attr}是{val}。",
                metadata={},
            ))

        # Inject n_dist distractor turns
        for d in range(n_dist):
            adapter.ingest_turn(TurnEvent(
                turn_id=f"sc_d_{d}",
                subject_id="span_user",
                session_id=f"sc_sd_{d // 10}",
                logical_time="2026-02-01T00:00:00Z",
                speaker="user",
                text=f"第 {d} 条日常记录：今天天气不错，处理了一些常规邮件与文档归档工作。",
                metadata={},
            ))
        ingest_ms = (time.monotonic() - t_ing0) * 1000.0

        hits = 0
        latencies: List[float] = []
        retrieved_tok_counts: List[int] = []
        budget_violations = 0

        for _ev_id, _attr, val, q_text in needles:
            t_q0 = time.monotonic()
            chunks = adapter.retrieve("span_user", q_text, budget_tokens)
            latencies.append((time.monotonic() - t_q0) * 1000.0)
            ctx, tok_est = diagnostic_context(chunks, budget_tokens)
            retrieved_tok_counts.append(tok_est)
            if tok_est > budget_tokens:
                budget_violations += 1
            if val in ctx:
                hits += 1

        latencies.sort()
        p50 = _nearest_rank_percentile(latencies, 0.50)
        p95 = _nearest_rank_percentile(latencies, 0.95)
        avg_tok = sum(retrieved_tok_counts) / max(1, len(retrieved_tok_counts))
        max_tok = max(retrieved_tok_counts) if retrieved_tok_counts else 0
        if first_tier_avg_tokens is None:
            first_tier_avg_tokens = max(1.0, avg_tok)
        bloat_ratio = avg_tok / first_tier_avg_tokens

        results.append(SpanTierResult(
            plugin_id=meta.plugin_id,
            distractor_turns=n_dist,
            full_evidence_rate=hits / len(needles),
            ingest_ms_total=round(ingest_ms, 2),
            query_p50_ms=round(p50, 3),
            query_p95_ms=round(p95, 3),
            avg_retrieved_tokens=round(avg_tok, 1),
            max_retrieved_tokens=max_tok,
            budget_tokens=budget_tokens,
            budget_violations=budget_violations,
            token_bloat_ratio=round(bloat_ratio, 3),
        ))

    return results
