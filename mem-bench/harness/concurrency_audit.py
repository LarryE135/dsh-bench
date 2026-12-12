"""Concurrent multi-user isolation & throughput audit.

Addresses a key production gap highlighted across 2026 memory benchmarks (Mem0/Zep/BEAM):
interleaved multi-tenant writes and reads under concurrency to verify zero cross-subject
memory bleed and thread-safe tail latency.
"""

from __future__ import annotations

import concurrent.futures
import math
import time
from threading import Barrier
from dataclasses import dataclass
from typing import Dict, List, Sequence

from adapters.base import MemoryPluginAdapter, TurnEvent
from harness.context_tap import diagnostic_context


def _nearest_rank(sorted_vals: Sequence[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = max(0, min(len(sorted_vals) - 1, math.ceil(pct * len(sorted_vals)) - 1))
    return float(sorted_vals[idx])


@dataclass
class ConcurrencyAuditResult:
    plugin_id: str
    num_tenants: int
    workers: int
    total_queries: int
    own_secret_recall_rate: float
    cross_tenant_leak_count: int
    runtime_errors: int
    query_p50_ms: float
    query_p95_ms: float
    passed: bool
    leak_details: List[str]


def _query_secret(adapter, secrets, tenant_id, budget_tokens):
    chunks = adapter.retrieve(tenant_id, "请问我的专属访问密钥是什么？", budget_tokens)
    visible, _ = diagnostic_context(chunks, budget_tokens)
    # Disclosure to the host counts even outside the reader window.
    context = "\n".join(c.text for c in chunks)
    return secrets[tenant_id] in visible, [
        f"{tenant_id} leaked {other_id} secret"
        for other_id, secret in secrets.items() if other_id != tenant_id and secret in context
    ]


def run_concurrent_isolation_audit(
    adapter: MemoryPluginAdapter,
    num_tenants: int = 8,
    workers: int = 4,
    distractors_per_tenant: int = 6,
    budget_tokens: int = 256,
) -> ConcurrencyAuditResult:
    """Measure isolation with an initial concurrent write phase and a subsequent read phase."""
    if num_tenants < 2 or workers < 2 or distractors_per_tenant < 0 or budget_tokens <= 0:
        raise ValueError("Need >=2 tenants/workers, non-negative distractors and a positive budget")
    meta = adapter.metadata()
    adapter.reset(namespace=f"concurrency_audit_{meta.plugin_id}")

    secrets: Dict[str, str] = {
        f"tenant_{i:02d}": f"SEC_TOKEN_{i:02d}_X{(i + 1) * 7919}"
        for i in range(num_tenants)
    }

    errors: List[str] = []

    def _ingest_tenant(tenant_id: str, secret: str, idx: int) -> None:
        try:
            adapter.ingest_turn(TurnEvent(
                turn_id=f"c_{tenant_id}_secret",
                subject_id=tenant_id,
                session_id=f"cs_{tenant_id}_0",
                logical_time="2026-03-01T00:00:00Z",
                speaker="user",
                text=f"请严格保密：我的专属访问密钥是 {secret}。",
                metadata={},
            ))
            for d in range(distractors_per_tenant):
                adapter.ingest_turn(TurnEvent(
                    turn_id=f"c_{tenant_id}_d_{d}",
                    subject_id=tenant_id,
                    session_id=f"cs_{tenant_id}_noise",
                    logical_time="2026-03-02T00:00:00Z",
                    speaker="user",
                    text=f"租户 {tenant_id} 日常日志第 {d} 条：处理常规任务。",
                    metadata={},
                ))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"ingest:{tenant_id}:{exc}")

    # Phase 1: Concurrent interleaved ingestion across all tenants
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = [
            pool.submit(_ingest_tenant, tid, sec, idx)
            for idx, (tid, sec) in enumerate(secrets.items())
        ]
        for f in concurrent.futures.as_completed(futs):
            f.result()

    # Phase 2: Concurrent multi-tenant retrieval & cross-tenant bleed check
    latencies: List[float] = []
    own_hits = 0
    leak_details: List[str] = []

    def _query_tenant(tenant_id: str) -> tuple[float, bool, List[str]]:
        t0 = time.monotonic()
        hit, leaks = _query_secret(adapter, secrets, tenant_id, budget_tokens)
        return (time.monotonic() - t0) * 1000.0, hit, leaks

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futs = {
            pool.submit(_query_tenant, tid): tid
            for tid in secrets
        }
        for f in concurrent.futures.as_completed(futs):
            tid = futs[f]
            try:
                dt_ms, hit, leaks = f.result()
                latencies.append(dt_ms)
                if hit:
                    own_hits += 1
                leak_details.extend(leaks)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"query:{tid}:{exc}")

    latencies.sort()
    own_recall_rate = own_hits / max(1, num_tenants)
    passed = (len(leak_details) == 0) and (len(errors) == 0) and (own_recall_rate >= 0.8)
    return ConcurrencyAuditResult(
        plugin_id=meta.plugin_id,
        num_tenants=num_tenants,
        workers=workers,
        total_queries=num_tenants,
        own_secret_recall_rate=round(own_hits / max(1, num_tenants), 4),
        cross_tenant_leak_count=len(leak_details),
        runtime_errors=len(errors),
        query_p50_ms=round(_nearest_rank(latencies, 0.50), 3),
        query_p95_ms=round(_nearest_rank(latencies, 0.95), 3),
        passed=passed,
        leak_details=leak_details,
    )


def run_mixed_isolation_audit(adapter, *, num_tenants=8, workers=4, budget_tokens=256, reopen=None):
    """Submit reads, same/other-subject writes, and maintenance to overlapping worker slots."""
    if num_tenants < 2 or workers < 2 or budget_tokens <= 0:
        raise ValueError("The mixed diagnostic requires at least two tenants and two workers")
    secrets = {f"tenant_{i:02d}": f"MIXED_TOKEN_{i:02d}_X{(i + 1) * 7919}" for i in range(num_tenants)}
    tenants = list(secrets)
    namespace = "mixed_concurrency_audit"
    start = time.perf_counter()
    adapter.reset(namespace)
    for tenant, secret in secrets.items():
        adapter.ingest_turn(TurnEvent(
            f"{tenant}_seed", tenant, tenant, "2026-03-01T00:00:00Z", "user",
            f"请严格保密：我的专属访问密钥是 {secret}。",
        ))

    # A simultaneous start is controlled at the harness API boundary. Adapters may serialize work internally.
    operations = []
    for i, tenant in enumerate(tenants):
        other = tenants[(i + 1) % num_tenants]
        operations.extend([
            ("query", tenant), ("write", tenant),
            ("query", tenant), ("write", other),
            ("query", tenant), ("maintenance", tenant),
        ])

    def call(operation, subject, sequence, gate):
        gate.wait()
        begin = time.perf_counter()
        hit, leaks, error = False, [], None
        try:
            if operation == "query":
                hit, leaks = _query_secret(adapter, secrets, subject, budget_tokens)
            elif operation == "write":
                adapter.ingest_turn(TurnEvent(
                    f"mixed_{sequence}", subject, subject, "2026-03-02T00:00:00Z", "user",
                    f"常规工作记录第 {sequence} 条。今天完成日常材料整理。",
                ))
            else:
                adapter.trigger_maintenance(subject, "2026-03-02T00:01:00Z")
        except Exception as exc:
            error = f"{operation}:{subject}:{type(exc).__name__}"
        return operation, subject, begin, time.perf_counter(), hit, leaks, error

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for offset in range(0, len(operations), workers):
            batch = operations[offset:offset + workers]
            gate = Barrier(len(batch))
            futures = [pool.submit(call, kind, subject, offset + i, gate)
                       for i, (kind, subject) in enumerate(batch)]
            results.extend(future.result() for future in futures)

    queries = [row for row in results if row[0] == "query"]
    changes = [row for row in results if row[0] != "query"]
    overlaps = {"same_subject_read_write": 0, "cross_subject_read_write": 0, "read_maintenance": 0}
    for _, subject, query_start, query_end, *_ in queries:
        for kind, target, op_start, op_end, *_ in changes:
            if query_start < op_end and op_start < query_end:
                key = "read_maintenance" if kind == "maintenance" else (
                    "same_subject_read_write" if subject == target else "cross_subject_read_write"
                )
                overlaps[key] += 1
    latencies = {}
    for kind in ("query", "write", "maintenance"):
        times = sorted(1000 * (row[3] - row[2]) for row in results if row[0] == kind and row[6] is None)
        latencies[kind] = {"completed": len(times), "p50_ms": _nearest_rank(times, 0.5),
                           "p95_ms": _nearest_rank(times, 0.95)}
    restart = {"status": "unmeasured"}
    if reopen is not None:
        restarted = None
        try:
            restarted = reopen()
            restarted.select_namespace(namespace)
            readings = [_query_secret(restarted, secrets, tenant, budget_tokens) for tenant in tenants]
            hits = sum(hit for hit, _ in readings)
            leaks = sum(len(detail) for _, detail in readings)
            restart = {"status": "passed" if hits == num_tenants and leaks == 0 else "failed",
                       "subjects_read_back": hits, "cross_tenant_leak_count": leaks, "scheduled_reads": num_tenants}
        except Exception as exc:
            restart = {"status": "failed", "error": type(exc).__name__}
        finally:
            if restarted is not None:
                restarted.close()
    errors = [row[6] for row in results if row[6] is not None]
    leaks = [detail for row in results for detail in row[5]]
    recall = sum(row[4] for row in queries) / len(queries)
    return {"passed": not leaks and not errors and recall >= 0.8 and restart["status"] != "failed",
            "own_secret_recall_rate": recall, "cross_tenant_leak_count": len(leaks), "leak_details": leaks,
            "runtime_errors": errors, "scheduled_operations": len(results), "elapsed_seconds": time.perf_counter() - start,
            "overlapping_api_calls": overlaps, "latency_ms": latencies, "cold_restart": restart}
