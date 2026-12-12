"""Same-input consistency, not a statistical estimate or an alternative quality score."""
from collections import Counter, defaultdict

from harness.lab_protocol import CRITICAL, pretest_stages


def stability(workload, pairs):
    """Only compare complete groups. The caller separately checks the exact trial matrix."""
    n = workload["repeat"]
    if n == 1 or not pairs or any(p["error"] for p in pairs):
        return None
    groups = defaultdict(list)
    for p in pairs:
        groups[p["case"], p["budget"]].append(p)
    expected = len(workload.get("selection", ())) or len(workload["scripts"]) * len(workload["budgets"])
    if len(groups) != expected or any([p["round"] for p in g] != list(range(1, n + 1)) for g in groups.values()):
        return None
    pretests = {s["case"]: set(pretest_stages(s)) for s in workload["scripts"]}
    counts, changes = Counter(), []
    for (case, budget), trials in groups.items():
        for rows in zip(*(p["rows"] for p in trials), strict=True):
            row = rows[0]
            key = row["arm"] + "/" + row["stage"]
            observations = [p["evidence"][key] for p in trials]
            # The row includes status, violation slots, reasons and dependency failures.
            # A token-count difference alone is not hit drift. Budget failures are in the row.
            verdict = [i for i, r in enumerate(rows, 1) if r != row]
            fields = [{"round": i, "fields": sorted(k for k in obs if k != "tokens" and obs[k] != observations[0][k])}
                      for i, obs in enumerate(observations[1:], 2)]
            fields = [entry for entry in fields if entry["fields"]]
            evidence = [entry["round"] for entry in fields]
            critical = [i for i, r in enumerate(rows, 1) if CRITICAL.intersection(r["reasons"])]
            statuses = [r["status"] for r in rows]
            counts["points"] += 1
            counts["always_pass"] += int(set(statuses) == {"pass"})
            counts["always_fail"] += int(set(statuses) == {"fail"})
            counts["ever_critical"] += bool(critical)
            counts["intermittent_critical"] += 0 < len(critical) < n
            if verdict or evidence:
                pretest = row["stage"] in pretests[case]
                counts["unstable"] += 1
                counts["pretest"] += pretest
                counts["verdict"] += bool(verdict)
                counts["evidence"] += bool(evidence)
                changes.append({"case": case, "budget": budget, "arm": row["arm"], "stage": row["stage"],
                                "statuses": statuses, "pretest": pretest, "critical_rounds": critical,
                                "verdict_rounds": verdict, "evidence_rounds": evidence, "evidence_fields": fields})
    keys = ("points", "always_pass", "always_fail", "ever_critical", "intermittent_critical",
            "unstable", "pretest", "verdict", "evidence")
    return {"counts": {k: counts[k] for k in keys}, "changes": changes}


def unstable_points(target):
    return {(r["case"], r["budget"], r["arm"], r["stage"]) for r in (target.get("stability") or {}).get("changes", ())}


def expanded_instability(before, after):
    """An already unstable point can drift in another field or round without a new failure."""
    def changes(target):
        for r in (target.get("stability") or {}).get("changes", ()):
            point = (r["case"], r["budget"], r["arm"], r["stage"])
            events = {(item["round"], k) for item in r["evidence_fields"] for k in item["fields"]}
            events.update((n, "verdict") for n in r["verdict_rounds"])
            yield point, events

    prior = dict(changes(before))
    result = []
    for point, events in changes(after):
        if point not in prior:  # separately counted as a new point
            continue
        delta = sorted(events - prior[point])
        if delta:
            result.append({"point": list(point), "added": [{"round": i, "field": k} for i, k in delta]})
    return result


def quality_failed(target):
    s = target["summary"]
    return bool(not target["pairs"] or s["execution_errors"] or s["fail"] or s["inconclusive"] or unstable_points(target))
