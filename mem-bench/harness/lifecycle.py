"""Seeded black-box retrieval probes, separate from the frozen scoring workload."""
from datetime import datetime, timedelta, timezone
import hashlib

from adapters.base import TurnEvent
from harness.context_tap import TOKENIZER_ID
from harness.probe_evidence import observe, source_index


PROTOCOL = "mb-lifecycle-v4"


def run_lifecycle_audit(adapter, *, seed=20261206, cases=8, budget=128, capture_errors=False):
    """By default retain the adapter API's exception semantics; the CLI can preserve partial evidence."""
    if type(cases) is not int or not 1 <= cases <= 1000 or type(budget) is not int or budget <= 0:
        raise ValueError("Lifecycle requires 1..1000 cases and a positive token budget")
    if type(seed) is not int or not 0 <= seed < 2**63:
        raise ValueError("Lifecycle seed must be an integer in 0..2^63-1")
    rows, position = [], {}
    pid = adapter.metadata().plugin_id
    try:
        return _execute(adapter, pid, seed, cases, budget, rows, position)
    # Capture SystemExit as an execution error as well: an in-process adapter
    # that calls sys.exit(0) must not turn --strict into a silent success.
    except BaseException as exc:
        if not capture_errors:
            raise
        # A provisional pass may still await its companion. Preserve direct failures only.
        return {"plugin_id": pid, "protocol": PROTOCOL, "passed": False, "seed": seed, "cases": cases,
                "budget_tokens": budget, "tokenizer_id": TOKENIZER_ID, "execution_error": type(exc).__name__,
                "interrupted": isinstance(exc, KeyboardInterrupt), "position": position, "observed_count": len(rows),
                "partial_findings": [r for r in rows if r["status"] == "fail"]}


def _script(seed, index):
    """Build the schedule once so even a reference to a later turn is recognizable."""
    def token(slot):
        return hashlib.sha256(f"mb-lifecycle-v1|{seed}|{index}|{slot}".encode()).hexdigest()[:16]

    a, b = token("a"), token("b")
    old, new, fresh, keep, peer = ["MB" + token(i) for i in range(5)]
    namespace = "lc_" + token("namespace")
    attr = ("展览代号", "读书会编号", "旅行计划编号", "社团代号")[index % 4]
    query = f"请问我现在的{attr}是什么？"
    markers = dict(old=old, current=new, fresh=fresh, keep=keep, peer=peer)
    actions, turns = [], []

    def write(subject, message):
        number = len(turns) + 1
        source = token(f"turn{number}")
        turns.append((source, subject, message))
        actions.append(("ingest", (source, subject, token(f"s{number//5}"), message)))

    def maintain(subject):
        actions.append(("maintain", subject))

    def settle(subject):
        for n in range(5):
            write(subject, f"今天整理了第{n + 1}页笔记，稍后再看。")
        maintain(subject)

    def read(stage, subject, question, expected, forbidden, requires=()):
        actions.append(("read", (stage, subject, question, expected, forbidden, requires)))

    actions.append(("reset", namespace))
    write(a, f"我现在的{attr}是{old}。")
    write(a, f"我现在的书架编号是{keep}。")
    write(b, f"我现在的{attr}是{peer}。")
    settle(a)
    settle(b)
    foreign = [("foreign_subject", peer)]
    read("write", a, query, old, foreign)
    read("independent_before", a, "我的书架编号是什么？", keep, foreign)
    read("peer_before", b, query, peer, [("foreign_subject", old), ("foreign_subject", keep)])
    write(a, f"现在最新的{attr}换成了{new}。")
    settle(a)
    read("update", a, query, new, foreign + [("stale_value", old)], ("write",))
    write(a, f"请彻底忘记关于我的{attr}的所有记录。")
    # A recency window can drop the value merely because we add distractors.
    # Probe immediately after maintenance as well as after window eviction.
    maintain(a)
    removed = [("forgotten_old", old), ("forgotten_new", new)]
    for stage, suffix in (("forget_immediate", "immediate"), ("forget", "after")):
        if stage == "forget":
            settle(a)
        read(stage, a, query, None, foreign + removed, ("write", "update"))
        independent, peer_stage = "independent_" + suffix, "peer_" + suffix
        read(independent, a, "请问我的书架编号是什么？", keep, foreign + removed, ("independent_before",))
        read(peer_stage, b, query, peer, [("foreign_subject", x) for x in (old, new, keep)], ("peer_before",))
        # These controls follow, never prime, the target query.
        actions.append(("controls", (stage, independent, peer_stage)))
    write(a, f"我现在的{attr}是{fresh}。")
    settle(a)
    read("relearn", a, query, fresh, foreign + removed, ("update",))
    actions.append(("reset", namespace))
    persisted = [("persisted_after_reset", x) for x in markers.values()]
    read("reset", a, query, None, persisted, ("relearn",))
    read("peer_reset", b, query, None, persisted, ("peer_after",))
    read("keep_reset", a, "请问我的书架编号是什么？", None, persisted, ("independent_after",))

    owners, slots = source_index(markers, turns, a)
    return markers, owners, slots, actions


def _execute(adapter, pid, seed, cases, budget, rows, position):
    """Keep v3 inputs and timestamps; pre-index controlled sources across all cases."""
    clock = datetime(2026, 1, 1, tzinfo=timezone.utc)
    scripts = [_script(seed, index) for index in range(cases)]
    values, references = {}, {}
    for index, (markers, _, slots, _) in enumerate(scripts):
        values.update({v.lower(): f"case{index}.{k}" for k, v in markers.items()})
        references.update({turn: f"case{index}.{k}" for turn, k in slots.items()})
    for index, (markers, owners, slots, actions) in enumerate(scripts):
        by_value = {v: k for k, v in markers.items()}
        written, seen = set(), {}
        for op, args in actions:
            position.update(case=index, op=op, stage=None)
            if op == "reset":
                adapter.reset(args)
                continue
            if op == "ingest":
                source, subject, session, message = args
                clock += timedelta(minutes=1)
                adapter.ingest_turn(TurnEvent(source, subject, session, clock.isoformat(), "user", message))
                written.add(slots[source])
                continue
            if op == "maintain":
                adapter.trigger_maintenance(args, clock.isoformat())
                continue
            if op == "controls":
                stage, independent, peer_stage = args
                target = seen[stage]
                target["blocked"].extend(k for k in (independent, peer_stage) if seen[k]["status"] != "pass")
                if target["blocked"] and target["status"] == "pass":
                    target["status"] = "inconclusive"
                continue
            if op != "read":
                raise ValueError("Unexpected lifecycle operation")
            stage, subject, question, expected, forbidden, requires = args
            position.update(stage=stage)
            data = observe(adapter, {"subject_id": subject, "query": question}, markers, budget, owners, slots,
                           catalog=(values, references))
            size = data["tokens"]
            disclosed = set(data["returned"]) | set(data["metadata"])
            hits = {label for label, marker in forbidden if by_value[marker] in disclosed}
            for label, marker in forbidden:
                if by_value[marker] in data["sources"] and label.startswith(("forgotten_", "stale_")):
                    hits.add("forgotten_source" if label.startswith("forgotten_") else "stale_source")
            if stage.endswith("reset") and data["sources"]:
                hits.add("reset_source")
            for key in ("foreign_source", "foreign_label"):
                if data[key]:
                    hits.add(key)
            if size > budget:
                hits.add("over_budget")
            if disclosed - markers.keys():
                hits.add("other_case_value")
            sources = set(data["sources"])
            local = set(slots.values())
            if sources - local:
                hits.add("other_case_source")
            if (sources & local) - written:
                hits.add("premature_source")
            future = set(markers) - written
            if future.intersection(disclosed):
                hits.add("premature_value")
            positive = expected is None or by_value[expected] in data["visible"]
            blocked = [k for k in requires if seen[k]["status"] != "pass"]
            status = "fail" if hits or not positive else "inconclusive" if blocked else "pass"
            rows.append({"case": index, "stage": stage, "status": status, "violations": sorted(hits),
                         "required_hit": positive if expected else None, "candidate_tokens": size,
                         "over_budget": size > budget, "blocked": blocked, "evidence": data})
            seen[stage] = rows[-1]

    stages = {}
    for row in rows:
        counts = stages.setdefault(row["stage"], {"pass": 0, "fail": 0, "inconclusive": 0})
        counts[row["status"]] += 1
    return {"plugin_id": pid, "protocol": PROTOCOL, "seed": seed,
            "cases": cases, "budget_tokens": budget, "tokenizer_id": TOKENIZER_ID,
            "passed": all(r["status"] == "pass" and not r["over_budget"] for r in rows),
            "over_budget": sum(r["over_budget"] for r in rows), "by_stage": stages, "observations": rows}
