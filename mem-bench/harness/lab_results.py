"""Local lab artifacts: rederive verdicts instead of trusting reported totals."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import platform
import re

from adapters import strict_json
from harness.lab_protocol import (CRITICAL, FAMILIES, PRESET_IDS, case_catalog, digest, execute_pair, judge_pair,
                                  make_script, partial_findings, plan)
from harness.lab_stability import expanded_instability, stability, unstable_points
from harness.pipeline import HARNESS_VERSION, atomic_write_json
from harness.run_identity import system_name


RUN_SCHEMA = "mem-bench.lab.4"


def new_report(workload):
    return {"schema": RUN_SCHEMA, "harness_version": HARNESS_VERSION, "formal": False,
            "environment": {"os": system_name(), "python": platform.python_version()},
            "plan": workload, "workload_sha256": digest(workload), "state": "running", "targets": []}


def write_run(folder, report):
    payload = dict(report)
    payload.pop("content_sha256", None)
    payload["content_sha256"] = digest(payload)
    atomic_write_json(folder / "lab.json", payload)


def coordinates(workload):
    selected = set(map(tuple, workload.get("selection", [])))
    for script in workload["scripts"]:
        for budget in workload["budgets"]:
            if not selected or (script["case"], budget) in selected:
                yield script, budget


def trials(workload):
    for number in range(1, workload["repeat"] + 1):
        for script, budget in coordinates(workload):
            yield number, script, budget


def _catalog(workload):
    if "catalog_cases" in workload:
        return case_catalog(make_script(workload["seed"], i) for i in workload["catalog_cases"])
    return case_catalog(workload["scripts"])


def summarize(pairs):
    rows = [r for item in pairs for r in item["rows"]]
    statuses = Counter(r["status"] for r in rows)
    reasons = Counter(s for r in rows for s in r["reasons"])
    partial = [r for item in pairs for r in item.get("partial_findings", [])]
    return {**{name: statuses[name] for name in ("pass", "fail", "inconclusive")},
            "critical": sum(bool(set(r["reasons"]) & CRITICAL) for r in rows),
            "partial_findings": len(partial),
            "partial_critical": sum(bool(set(r["reasons"]) & CRITICAL) for r in partial),
            "execution_errors": sum(item["error"] is not None for item in pairs),
            "reasons": dict(sorted(reasons.items()))}


def add_target(report, adapter, preset=None):
    meta = adapter.metadata()
    if any(type(s) is not str or not s.strip() for s in (meta.plugin_id, meta.version, meta.commit_hash)):
        raise ValueError("Expected nonempty plugin ID, version and commit label")
    if any(t["id"] == meta.plugin_id for t in report["targets"]):
        raise ValueError("Duplicate plugin ID in lab batch")
    target = {"id": meta.plugin_id, "version": meta.version, "commit": meta.commit_hash,
              "preset": preset, "pairs": [], "summary": summarize([]), "stability": None}
    report["targets"].append(target)
    return target


def run_target(workload, adapter, target, progress=lambda n, total: None):
    total = sum(1 for _ in trials(workload))
    catalog = _catalog(workload)
    for number, (attempt, script, budget) in enumerate(trials(workload), 1):
        result = execute_pair(adapter, script, budget, catalog)
        # Do not mix direct counterexamples from an incomplete pair into completed counts.
        item = {"round": attempt, "case": script["case"], "budget": budget, **result, "rows": []}
        if result["error"]:
            item["partial_findings"] = partial_findings(script, budget, result["evidence"], catalog)
        else:
            item["rows"] = judge_pair(script, budget, result["evidence"], catalog)
        target["pairs"].append(item)
        if result["error"] and result["error"]["interrupted"]:
            target["summary"] = summarize(target["pairs"])
            raise KeyboardInterrupt
        progress(number, total)
        if result["error"]:
            break  # the adapter may no longer be usable; continue with the next target
    target["summary"] = summarize(target["pairs"])
    target["stability"] = stability(workload, target["pairs"])


def finish(report, interrupted=False):
    for t in report["targets"]:
        t["summary"] = summarize(t["pairs"])
    if interrupted:
        report["state"] = "interrupted"
        return
    # Apply the same complete-matrix check before publication and on disk reload.
    report["state"] = "complete"
    try:
        _validate_complete(report)
    except ValueError:
        report["state"] = "error"


def check_diff(filename, result):
    data = strict_json.loads(Path(filename).read_text(encoding="utf-8"))
    if digest(data) != digest(result):
        raise ValueError("Retest diff does not match recomputed changes")


def _fields(obj, keys):
    if type(obj) is not dict or set(obj) != set(keys):
        raise ValueError("Unexpected lab fields or missing metadata")


def _check_scope(run):
    focused = "selection" in run["plan"]
    fields = {"schema", "harness_version", "formal", "environment", "plan", "workload_sha256", "state", "targets"}
    _fields(run, fields | ({"source"} if focused else set()))
    if focused:
        _fields(run["source"], {"content_sha256", "id", "coverage"})
        if (len(run["targets"]) != 1 or type(run["source"]["id"]) is not str or not run["source"]["id"].strip()
                or not re.fullmatch(r"[0-9a-f]{64}", run["source"]["content_sha256"])):
            raise ValueError("Invalid retest provenance")
        scope = run["source"]["coverage"]
        _fields(scope, {"requested", "parent_pairs", "parent_focused", "sentinels"})
        size, sentinels, requested = scope["parent_pairs"], scope["sentinels"], scope["requested"]
        _sentinel_limit(requested)
        selection = run["plan"]["selection"]
        if type(sentinels) is not list or type(selection) is not list:
            raise ValueError("Invalid retest coordinates")
        omitted = size - len(selection) if type(size) is int else -1
        universe = run["plan"]["catalog_cases"]
        if (not isinstance(universe, list) or not universe or omitted < 0 or size > 8 * len(universe)
                or type(scope["parent_focused"]) is not bool
                or (not scope["parent_focused"] and (size % len(universe) or
                    size < len(universe) * len(run["plan"]["budgets"])))
                or digest(sentinels) != digest([p for p in selection if p in sentinels])
                or (requested == "all" and omitted)
                or (requested != "all" and len(sentinels) != min(requested, omitted + len(sentinels)))):
            raise ValueError("Invalid retest coverage")


def load_run(filename):
    filename = Path(filename)
    if filename.is_dir():
        filename = filename / "lab.json"
    run = strict_json.loads(filename.read_text(encoding="utf-8"))
    if (type(run) is not dict or run.get("schema") != RUN_SCHEMA or run.get("formal") is not False or
            run.get("state") != "complete" or run.get("harness_version") != HARNESS_VERSION):
        raise ValueError("Expected a complete, current, non-formal lab.json")
    checksum = run.pop("content_sha256", None)
    if checksum != digest(run):
        raise ValueError("Lab report checksum mismatch")
    _validate_complete(run)
    run["content_sha256"] = checksum
    return run


def _validate_complete(run):
    try:
        _check_scope(run)
        workload = run["plan"]
        expected = plan(workload["seed"], [s["case"] for s in workload["scripts"]], workload["budgets"],
                        workload.get("selection"), repeat=workload["repeat"], catalog_cases=workload.get("catalog_cases"))
        if digest(expected) != run["workload_sha256"] or digest(workload) != digest(expected):
            raise ValueError("Lab script does not match generator")
        _fields(run["environment"], {"os", "python"})
        if any(type(run["environment"][key]) is not str or not run["environment"][key]
               for key in ("os", "python")):
            raise ValueError("Missing lab environment")
        catalog = _catalog(expected)
        targets = run["targets"]
        if not isinstance(targets, list) or not targets or len({t["id"] for t in targets}) != len(targets):
            raise ValueError("Missing or duplicate lab targets")
        for t in targets:
            _fields(t, {"id", "version", "commit", "preset", "pairs", "summary", "stability"})
            if t["preset"] is not None and (type(t["preset"]) is not str or PRESET_IDS.get(t["preset"]) != t["id"]):
                raise ValueError("Invalid lab preset")
            if any(type(t[k]) is not str or not t[k].strip() for k in ("id", "version", "commit")):
                raise ValueError("Invalid plugin metadata")
            if type(t["pairs"]) is not list:
                raise ValueError("Invalid pairs")
            for item, (attempt, script, budget) in zip(t["pairs"], trials(expected), strict=True):
                _fields(item, {"case", "budget", "round", "evidence", "error", "rows"})
                if (type(item["round"]) is not int or item["round"] != attempt
                        or item["error"] is not None or type(item["case"]) is not int or type(item["budget"]) is not int
                        or item["case"] != script["case"] or item["budget"] != budget or type(item["evidence"]) is not dict):
                    raise ValueError("Wrong or incomplete lab pair")
                if digest(item["rows"]) != digest(judge_pair(script, budget, item["evidence"], catalog)):
                    raise ValueError("Observation verdict mismatch")
            if digest(t["stability"]) != digest(stability(expected, t["pairs"])):
                raise ValueError("Lab stability mismatch")
            if digest(t["summary"]) != digest(summarize(t["pairs"])):
                raise ValueError("Lab summary mismatch")
    except (KeyError, AttributeError, TypeError) as exc:
        raise ValueError("Malformed lab report") from exc


def select_target(run, plugin_id):
    chosen = [t for t in run["targets"] if plugin_id is None or t["id"] == plugin_id]
    if len(chosen) != 1:
        raise ValueError("Select exactly one target using --before-id / --after-id")
    return chosen[0]


def _sentinel_limit(requested):
    if requested != "all" and (type(requested) is not int or not 0 <= requested <= 800):
        raise ValueError("Use --sentinels 0..800 or all")


def _sample(clean, seed, requested):
    """Round-robin over family/budget strata. Independent of target, platform and set order."""
    if requested == "all" or requested >= len(clean):
        return clean
    if not requested:
        return set()
    strata = {}
    for case, budget in clean:
        group = (case % len(FAMILIES), budget)
        strata.setdefault(group, []).append((case, budget))
    ranked = []
    for group, members in strata.items():
        order = digest(["sentinel-stratum-v1", seed, group])
        for rank, pair in enumerate(sorted(members, key=lambda p: (digest(["sentinel-v1", seed, p]), p))):
            ranked.append((rank, order, pair))
    return {p for _, _, p in sorted(ranked)[:requested]}


def select_problems(run, plugin_id, sentinels=0):
    """Keep every round of every problematic coordinate plus optional passing controls."""
    _sentinel_limit(sentinels)
    target = select_target(run, plugin_id)
    original = run["plan"]
    scope = {(p["case"], p["budget"]) for p in target["pairs"]}
    issues = {(p["case"], p["budget"]) for p in target["pairs"] if any(r["status"] != "pass" for r in p["rows"])}
    issues.update((i, b) for i, b, _, _ in unstable_points(target))
    sampled = _sample(scope - issues, original["seed"], sentinels)
    selected = issues | sampled
    if not selected:
        return None
    if selected != scope and any(target["summary"]["reasons"].get(name)
                                 for name in ("other_case_value", "other_case_source")):
        raise ValueError("Cross-case evidence depends on batch order. Use --sentinels all to replay the parent matrix")
    selection = [list(p) for p in sorted(selected)]
    pairs = [p for p in target["pairs"] if (p["case"], p["budget"]) in selected]
    universe = original.get("catalog_cases", [s["case"] for s in original["scripts"]])
    workload = plan(original["seed"], sorted({i for i, _ in selected}), sorted({b for _, b in selected}),
                    selection, repeat=original["repeat"], catalog_cases=universe)
    coverage = {"requested": sentinels, "parent_pairs": len(scope), "parent_focused": "selection" in original,
                "sentinels": [list(p) for p in sorted(sampled)]}
    # Projection is in-memory only; preserve the original content digest for provenance.
    return {**run, "plan": workload, "workload_sha256": digest(workload), "coverage": coverage,
            "targets": [{**target, "pairs": pairs, "summary": summarize(pairs), "stability": stability(workload, pairs)}]}


def verify_source(run, source):
    """Recompute the full projection including sentinels and coverage, not just its shape."""
    if "source" not in run or run["source"]["content_sha256"] != source["content_sha256"]:
        raise ValueError("Retest source digest mismatch")
    scope = run["source"]["coverage"]
    original = select_problems(source, run["source"]["id"], scope["requested"])
    if (not original or run["workload_sha256"] != original["workload_sha256"]
            or digest(scope) != digest(original["coverage"])):
        raise ValueError("Retest did not select exactly the source problems and requested sentinels")
    return original


def _exposure(row, pair):
    """Slot and disclosure level. A hidden hit becoming visible is a regression, too."""
    data = pair["evidence"][row["arm"] + "/" + row["stage"]]
    hits = {}
    for reason, slots in row["violations"].items():
        for slot in slots:
            if reason.endswith("_source"):
                hits[(reason, slot, "source")] = 1
            else:
                if slot in data["metadata"]:
                    hits[(reason, slot, "metadata")] = 1
                if slot in data["returned"]:
                    hits[(reason, slot, "text")] = 3 if slot in data["visible"] else 2 if slot in data["exact"] else 1
    return hits


def _increases(left, right):
    return [{"reason": name, "slot": slot, "channel": channel, "level": level}
            for (name, slot, channel), level in sorted(right.items()) if level > left.get((name, slot, channel), 0)]


def compare(before, after, before_id=None, after_id=None, allow_different=False):
    if before["state"] != "complete" or after["state"] != "complete":
        raise ValueError("Cannot compare an incomplete lab report")
    if before["workload_sha256"] != after["workload_sha256"]:
        raise ValueError("Workload mismatch: use identical protocol, seed, cases, budgets and script")
    left, right = select_target(before, before_id), select_target(after, after_id)
    if not allow_different and left["id"] != right["id"]:
        raise ValueError("Different plugin IDs; use --allow-different for an intentional cross-plugin comparison")

    def label(run, target):
        return {"id": target["id"], "version": target["version"], "commit": target["commit"],
                "environment": run["environment"], "content_sha256": run["content_sha256"]}

    counts = Counter()
    changes = []
    for x, y in zip(left["pairs"], right["pairs"], strict=True):
        for a, b in zip(x["rows"], y["rows"], strict=True):
            counts["observations"] += 1
            prior_hits, now_hits = _exposure(a, x), _exposure(b, y)
            if a == b and prior_hits == now_hits:
                counts["unchanged"] += 1
                continue
            added = sorted(set(b["reasons"]) - set(a["reasons"]))
            removed = sorted(set(a["reasons"]) - set(b["reasons"]))
            if b["status"] == "fail" and a["status"] != "fail":
                kind = "new_failure" if a["status"] == "pass" else "confirmed_failure"
            elif b["status"] == "pass":
                kind = "fixed" if a["status"] == "fail" else "confirmed_pass"
            elif b["status"] == "inconclusive" and a["status"] != "inconclusive":
                kind = "lost_evidence"
            else:
                kind = "changed_reasons"
            counts[kind] += 1
            added_hits, removed_hits = _increases(prior_hits, now_hits), _increases(now_hits, prior_hits)
            lost_control = set(b["blocked"]) - set(a["blocked"])
            risk = bool(added or added_hits or lost_control or kind in ("new_failure", "confirmed_failure", "lost_evidence"))
            counts["review"] += int(risk)
            critical = bool(CRITICAL.intersection(added) or any(h["reason"] in CRITICAL for h in added_hits))
            counts["new_critical"] += int(critical)
            changes.append({"round": y["round"], **{k: b[k] for k in ("case", "budget", "arm", "stage")}, "kind": kind,
                            "before": a["status"], "after": b["status"], "added": added, "removed": removed,
                            "added_hits": added_hits, "removed_hits": removed_hits, "new_critical": critical,
                            "prior_blocked": a["blocked"], "now_blocked": b["blocked"], "review": risk})
    keys = ("observations", "unchanged", "fixed", "new_failure", "lost_evidence", "confirmed_failure",
            "confirmed_pass", "changed_reasons", "new_critical", "review")
    new_unstable = sorted(unstable_points(right) - unstable_points(left))
    expanded = expanded_instability(left, right)
    return {"schema": "mem-bench.lab-diff.4", "formal": False, "workload_sha256": before["workload_sha256"],
            "before": label(before, left), "after": label(after, right), "seed": before["plan"]["seed"],
            "scope": "retest" if "selection" in before["plan"] else "batch",
            "repeat": before["plan"]["repeat"], "coverage": before.get("coverage"),
            "coordinates": len(left["pairs"]) // before["plan"]["repeat"],
            "new_instability": [list(point) for point in new_unstable],
            "expanded_instability": expanded,
            "counts": {**{k: counts[k] for k in keys}, "new_unstable": len(new_unstable),
                       "expanded_unstable": len(expanded)}, "changes": changes}
