"""§3.3 Exact deterministic SHA-256 stratified cluster percentile bootstrap (single & paired)."""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Sequence, Tuple


@dataclass
class BootstrapResult:
    point_estimate: Optional[float]
    ci_low: Optional[float]
    ci_high: Optional[float]
    status: str  # "ok" | "不可判"
    valid_resamples: int
    total_resamples: int
    first_iteration_indices: Dict[str, List[int]]
    value_histogram: Optional[Dict[float, int]] = None
    index_sha256: str = ""


@dataclass
class PairedBootstrapResult:
    system_x: str
    system_y: str
    metric_name: str
    delta_point: Optional[float]  # X - Y
    delta_ci_low: Optional[float]
    delta_ci_high: Optional[float]
    prob_x_gt_y: Optional[float]
    significant_direction: str  # "X>Y" | "Y>X" | "indeterminate" | "不可判"
    coverage_x: float
    coverage_y: float
    status: str  # "ok" | "不可判"
    valid_resamples: int
    total_resamples: int
    index_sha256: str = ""


def deterministic_bootstrap_indices(
    stratum_id: str,
    group_ids: Sequence[str],
    iteration_b: int,
    seed_prefix: str = "20261206",
) -> Tuple[List[int], List[str]]:
    """§3.3 Exact reproducible index generator:
    - Sort group_ids ascending by UTF-8 bytes.
    - For j = 0 .. n-1, compute SHA-256 of UTF-8 string `{seed_prefix}|{b}|{stratum_id}|{j}`.
    - Take first 8 bytes as unsigned big-endian integer mod n -> 0-based group index.
    """
    if "|" in stratum_id:
        raise ValueError(f"stratum_id must not contain '|': {stratum_id}")
    sorted_groups = sorted(group_ids, key=lambda s: s.encode("utf-8"))
    n = len(sorted_groups)
    if n == 0:
        return [], []

    indices: List[int] = []
    chosen: List[str] = []
    for j in range(n):
        payload = f"{seed_prefix}|{iteration_b}|{stratum_id}|{j}".encode("utf-8")
        digest = hashlib.sha256(payload).digest()
        idx = int.from_bytes(digest[:8], "big") % n
        indices.append(idx)
        chosen.append(sorted_groups[idx])
    return indices, chosen


def _validate_plan(strata_groups, iterations):
    if type(iterations) is not int or iterations < 2:
        raise ValueError("iterations must be >= 2")
    if not strata_groups or any(not gids or len(set(gids)) != len(gids) for gids in strata_groups.values()):
        raise ValueError("Expected nonempty strata of unique fact groups")
    if any("|" in sid for sid in strata_groups):
        raise ValueError("stratum_id must not contain '|'")
    return {sid: sorted(gids, key=str.encode) for sid, gids in sorted(strata_groups.items())}


def _estimate(value):
    # Undefined metrics must never become NaN/Infinity intervals or invalid JSON.
    if value is not None and (isinstance(value, bool) or not math.isfinite(value)):
        raise ValueError("Bootstrap estimators must return a finite number or None")
    return value


def _nearest_rank(per_thousand: int, iterations: int) -> int:
    """1-based nearest-rank order statistic for percentile p = per_thousand / 1000 (MBC-06).

    ``ceil(p * N)`` is evaluated in exact integer arithmetic.  ``round`` (banker's rounding)
    returned one rank too low for e.g. N=100 low tail (2 instead of 3) and N=101/103 high tail,
    while floating-point ``ceil(0.975 * N)`` can overshoot when p*N is an integer that is not
    representable in binary.  The formal 10,000-iteration ranks (250 / 9,750) are unchanged.
    """
    rank = (per_thousand * iterations + 999) // 1000
    return max(1, min(iterations, rank))


def stratified_cluster_bootstrap(
    strata_groups: Dict[str, Sequence[str]],
    estimator_fn: Callable,
    iterations: int = 10000,
    seed_prefix: str = "20261206",
    ci_low_rank_1based: Optional[int] = None,
    ci_high_rank_1based: Optional[int] = None,
    record_histogram: bool = False,
    *, metric_names: Optional[Sequence[str]] = None,
) -> BootstrapResult | Dict[str, BootstrapResult]:
    """§3.3. Single metric by default; vector estimates share one streaming index pass.

    Only numeric observations survive each iteration. The index commitment is SHA-256 of
    compact UTF-8 JSON lines [b, stratum_id, indices] in iteration then stratum order.
    """
    strata = _validate_plan(strata_groups, iterations)
    low = ci_low_rank_1based if ci_low_rank_1based is not None else _nearest_rank(25, iterations)
    high = ci_high_rank_1based if ci_high_rank_1based is not None else _nearest_rank(975, iterations)
    if not 1 <= low <= high <= iterations:
        raise ValueError("Invalid bootstrap order statistics")
    names = ("scalar",) if metric_names is None else tuple(metric_names)
    if not names or len(set(names)) != len(names):
        raise ValueError("Expected unique metric names")

    def estimate(payload):
        result = estimator_fn(payload)
        if metric_names is None:
            return {"scalar": _estimate(result)}
        return {name: _estimate(result[name]) for name in names}

    points = estimate({sid: [(gid, f"{sid}::{gid}::orig") for gid in gids] for sid, gids in strata.items()})
    values = {m: [] for m in names}
    first = {}
    commitment = hashlib.sha256()
    for b in range(iterations):
        payload = {}
        for sid, gids in strata.items():
            indices, chosen = deterministic_bootstrap_indices(sid, gids, b, seed_prefix)
            if b == 0:
                first[sid] = indices
            commitment.update(_index_line(b, sid, indices))
            payload[sid] = [(gid, f"{sid}::{gid}::b{b}_j{j}") for j, gid in enumerate(chosen)]
        sampled = estimate(payload)
        for m in names:
            if sampled[m] is not None:
                values[m].append(sampled[m])
    results = {}
    for m, observations in values.items():
        complete = points[m] is not None and len(observations) == iterations
        if complete:
            observations.sort()
        results[m] = BootstrapResult(
            points[m], observations[low - 1] if complete else None, observations[high - 1] if complete else None,
            "ok" if complete else "不可判", len(observations), iterations, first,
            dict(Counter(observations)) if record_histogram else None, commitment.hexdigest(),
        )
    return results["scalar"] if metric_names is None else results


def _index_line(b, sid, indices):
    return (json.dumps([b, sid, indices], ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")


def paired_bootstrap_compare(
    system_x: str,
    system_y: str,
    metric_name: str,
    strata_groups: Dict[str, Sequence[str]],
    estimator_x: Callable[[Dict[str, List[Tuple[str, str]]]], Optional[float]],
    estimator_y: Callable[[Dict[str, List[Tuple[str, str]]]], Optional[float]],
    coverage_x: float,
    coverage_y: float,
    iterations: int = 10000,
    seed_prefix: str = "20261206",
) -> PairedBootstrapResult:
    """§3.3 Paired comparison using IDENTICAL fact groups and IDENTICAL SHA-256 resampling indices."""
    low_rank = _nearest_rank(25, iterations)
    high_rank = _nearest_rank(975, iterations)

    sorted_strata = _validate_plan(strata_groups, iterations)
    commitment = hashlib.sha256()
    orig_payload = {
        sid: [(gid, f"{sid}::{gid}::orig") for gid in gids]
        for sid, gids in sorted_strata.items()
    }
    px = _estimate(estimator_x(orig_payload))
    py = _estimate(estimator_y(orig_payload))
    delta_point = (px - py) if (px is not None and py is not None) else None

    deltas: List[float] = []
    x_wins = 0
    uncomputable = 0

    for b in range(iterations):
        sample_payload: Dict[str, List[Tuple[str, str]]] = {}
        for sid, gids in sorted_strata.items():
            indices, chosen = deterministic_bootstrap_indices(sid, gids, b, seed_prefix=seed_prefix)
            commitment.update(_index_line(b, sid, indices))
            sample_payload[sid] = [(gid, f"{sid}::{gid}::b{b}_j{j}") for j, gid in enumerate(chosen)]
        vx = _estimate(estimator_x(sample_payload))
        vy = _estimate(estimator_y(sample_payload))
        if vx is None or vy is None:
            uncomputable += 1
        else:
            d = vx - vy
            deltas.append(d)
            if d > 0:
                x_wins += 1

    if delta_point is None or uncomputable > 0 or len(deltas) < iterations:
        return PairedBootstrapResult(
            system_x, system_y, metric_name, delta_point, None, None, None,
            "不可判", coverage_x, coverage_y, "不可判", len(deltas), iterations, commitment.hexdigest(),
        )

    deltas.sort()
    lo = deltas[low_rank - 1]
    hi = deltas[high_rank - 1]
    if lo > 0:
        direction = "X>Y"
    elif hi < 0:
        direction = "Y>X"
    else:
        direction = "indeterminate"

    return PairedBootstrapResult(
        system_x=system_x,
        system_y=system_y,
        metric_name=metric_name,
        delta_point=delta_point,
        delta_ci_low=lo,
        delta_ci_high=hi,
        prob_x_gt_y=x_wins / len(deltas),
        significant_direction=direction,
        coverage_x=coverage_x,
        coverage_y=coverage_y,
        status="ok",
        valid_resamples=len(deltas),
        total_resamples=iterations,
        index_sha256=commitment.hexdigest(),
    )


def planned_strata_groups(*suites: Dict[str, object]) -> Dict[str, List[str]]:
    """v0.2.3 (N-15 / S-22): §3.3 "按预注册互斥主层抽独立事实组" — the strata and fact groups of
    the bootstrap come from the FROZEN question package (questions and state chains of every
    suite passed), not from whatever answer records happen to exist. A planned group that has no
    answer row is still resampled (it then contributes no rows), so the point estimate and the
    interval are computed on the same planned set. Groups are UTF-8-byte sorted per stratum
    (the §3.3 index rule sorts again; this only makes the output deterministic)."""
    out: Dict[str, set] = {}
    for suite in suites:
        if not suite:
            continue
        for q in suite.get("questions", []) or []:  # type: ignore[union-attr]
            out.setdefault(str(q["stratum_id"]), set()).add(str(q["fact_group_id"]))
        for ch in suite.get("state_chains", []) or []:  # type: ignore[union-attr]
            out.setdefault(str(ch["stratum_id"]), set()).add(str(ch["fact_group_id"]))
    for sid in out:
        if "|" in sid:
            raise ValueError(f"stratum_id must not contain '|': {sid}")
    return {sid: sorted(g, key=lambda s: s.encode("utf-8")) for sid, g in sorted(out.items(), key=lambda kv: kv[0].encode("utf-8"))}
