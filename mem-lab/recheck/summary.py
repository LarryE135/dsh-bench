"""Coverage and reader diagnostics only. This command never dispatches prompts or assigns grades."""
from collections import Counter, defaultdict
from functools import lru_cache
import re

from .audit import seals
from .lab import archive as a, BASE, OUT, fixture, persist
from .reader import collect
from .verify_live import verify

RESULT = OUT / "result"
REPLAY_DATE = re.compile(r"2026[-年./]0?12|12月19日|今天.{0,4}\d{1,2}[:：]")


@lru_cache(None)
def question(key, qid):
    return next(q for q in fixture(key)["questions"] if q["qid"] == qid)


def values(q, text):
    """Exactly the R2 normalized required-values diagnostic. Does not test answer correctness."""
    assert q["required_facts"]
    text = a.norm(text)
    return int(all(a.norm(v) in text for v in q["required_facts"]))


def verify_lingshu():
    """Check the separate paced sample without pooling it with the burst runs."""
    from paired_recheck import ANSWER_SYSTEM, prepare_query
    from .clock import reader_system

    path = OUT / "lingshu/paced-multi_r2_01.jsonl"
    log = a.jl(path)
    s = fixture("xs01")
    writes = [r for r in log if r["event"] == "ingest"]
    reads = [r for r in log if r["event"] == "retrieve"]
    assert all(r["response"]["ok"] and not r.get("blocked") for r in log)
    assert len({r["owner"] for r in writes + reads}) == 1
    sessions = {}
    for n, (r, t) in enumerate(zip(writes, s["turns"], strict=True), 1):
        out = r["response"]
        assert out["status"] == "ACCEPT" and out["written"] and r["turn"] == n
        assert r["logical_time"] == out["logical_time"] == t["logical_time"]
        assert sessions.setdefault(t["session_id"], out["session"]) == out["session"]
    assert len(set(sessions.values())) == len(sessions)
    gap = min(r["gap_s"] for r in writes[1:])
    assert gap >= 8.5
    hits = 0
    questions = {q["qid"]: q for q in s["questions"]}
    for r in reads:
        q = questions.pop(r["qid"])
        assert r["turn"] == q["cutoff_turn"] and r["response"]["session"] == sessions[q["session_id"]]
        assert r["reader_system"] == reader_system(ANSWER_SYSTEM)
        assert r["reader"] == prepare_query(s, q, r["owner"], r["response"], historical_window=True)
        memory = r["reader"]["context"].split("\n\n【近期对话】\n")[0].removeprefix("【检索记忆】\n")
        hits += values(q, memory)
    assert not questions
    persist(RESULT / "lingshu.json", dict(sessions=len(sessions), writes=len(writes), reads=len(reads),
                                         min_gap_s=gap, values_256=hits, log=a.sha(path)))


def budget_metrics():
    slots = a.read(OUT / "archive/slots.json")
    messages = a.read(OUT / "archive/payloads.json")
    baseline = {x["plugin"]: x for x in a.csvdata(BASE / "result/diagnostics.csv") if x["mode"] == "normal"}
    by_plugin = defaultdict(Counter)
    for r in slots:
        if not r["job"].startswith("nn") or not r["positive"]:
            continue
        q = question(r["job"], r["qid"])
        msg = messages[r["request"]]
        user = msg["messages"][1]["content"]
        memory = user.split("\n\n【近期对话】\n")[0].removeprefix("【检索记忆】\n")
        assert a.token_len(memory) == r["tokens"]
        metrics = by_plugin[r["plugin"]]
        b = r["limit"]
        metrics[f"values_{b}"] += values(q, memory)
        metrics[f"verbatim_{b}"] += r["memory_exact"]
        if b == 256:
            metrics["n"] += 1
            metrics["verbatim_raw"] += r["raw_exact"]
    output = []
    for p, m in sorted(by_plugin.items()):
        assert m["n"] == 61 and int(baseline[p]["after_cut"]) == m["values_256"]
        output.append(dict(plugin=p, n=61, values_raw=int(baseline[p]["visible_raw"]), **{k: m[k] for k in
                           ("values_256", "values_1024", "verbatim_raw", "verbatim_256", "verbatim_1024")}))
    assert len(output) == 20
    a.table(RESULT / "budgets.csv", output)


def replay_metrics():
    old = {(x["plugin"], x["job"], x["qid"]): x for x in a.csvdata(BASE / "result/items.csv")}
    slots = a.read(OUT / "replay/slots.json")
    messages = a.read(OUT / "replay/payloads.json")
    by_key = {(r["plugin"], r["job"], r["qid"], r["track"], r["limit"]): r for r in slots}
    assert len(by_key) == len(slots)
    totals = defaultdict(Counter)
    for job in a.read(OUT / "jobs.json"):
        p, k = job["plugin"], job["job"]
        checked, proof = verify(OUT / "live" / p / (k + "-a1"), fixture(k))
        assert proof == job
        for q, row in checked:
            if not q["required_facts"]:
                continue
            prev = old[p, k.replace("xs", "nb"), q["qid"]]
            assert prev["reason"] == "answer"
            for name, track in (("out", "direct"), ("assisted", "assisted")):
                if name not in row:
                    continue
                m = totals[p, k[:2], track]
                m["n"] += 1
                m["r2_raw"] += int(prev["raw_values"])
                m["raw"] += values(q, "\n".join(c["text"] for c in row[name]["chunks"]))
                for b in (256, 1024):
                    item = by_key[p, k, q["qid"], track, b]
                    assert item["reason"] == "answer"
                    user = messages[item["request"]]["messages"][1]["content"]
                    m[str(b)] += values(q, user.split("\n\n【近期对话】\n")[0].removeprefix("【检索记忆】\n"))
    a.table(RESULT / "replay.csv", [dict(plugin=p, bank=bank, route=route, **m)
                                   for (p, bank, route), m in sorted(totals.items())])


def reader_metrics():
    baseline = {(x["plugin"], x["job"], x["qid"]): x for x in a.csvdata(BASE / "result/items.csv")}
    summary, hashes, first, clocks = {}, set(), {}, []
    details = []
    for name in ("archive", "clock", "replay"):
        plan, answers = collect(name, False)
        assert not hashes.intersection(answers)
        hashes.update(answers)
        summary[name] = dict(slots=len(plan["mapping"]), receipts=len(answers),
                             seal=a.sha(OUT / "reader" / name / "responses.json"))
        for row in plan["mapping"]:
            p, k, qid, b, h = (row[key] for key in ("plugin", "job", "qid", "limit", "request"))
            text = answers[h]
            q = question(k, qid)
            user = plan["requests"][h]["messages"][1]
            if name == "archive":
                first[p, k, qid, b] = (user, text)
            if name == "clock":
                previous_user, first_answer = first[p, k, qid, b]
                assert user == previous_user
                if p == "fish":
                    source = baseline[p, k, qid]
                    flags = [int(bool(REPLAY_DATE.search(x))) for x in (source["answer"], first_answer, text)]
                    clocks.append(dict(qid=qid, r2=flags[0], explanation=flags[1], final=flags[2]))
            details.append(dict(batch=name, **row, text_hash=a.digest(text),
                                all_values=values(q, text) if q["required_facts"] else None))
    assert len(clocks) == 65
    a.table(RESULT / "clock.csv", clocks)
    a.table(RESULT / "reader.csv", details)
    return summary


def main():
    RESULT.mkdir(exist_ok=True)
    a.spec()
    results = dict(archive_checksums=seals(), reader=reader_metrics())
    budget_metrics()
    replay_metrics()
    verify_lingshu()
    jobs = a.read(OUT / "jobs.json")
    results["live"] = dict(jobs=len(jobs), **{k: sum(row[k] for row in jobs)
                            for k in ("sessions", "owners", "writes", "reads", "questions")})
    reasons = Counter((r["old_reason"], r["reason"]) for r in a.read(OUT / "archive/slots.json")
                      if r["limit"] == 256)
    results["gates"] = [dict(old=x, new=y, n=n) for (x, y), n in sorted(reasons.items())]
    results["mnemon"] = a.read(OUT / "probes/mnemon61/result.json")
    assert a.sha(OUT / "probes/mnemon61/audit.jsonl") == results["mnemon"]["audit"]
    assert a.sha(OUT / "homes/mnemon61-mnemon-p0/mnemon-bridge-data/data/.dsh-memory-bodies.json") == results["mnemon"]["catalog"]
    persist(RESULT / "review.json", results)
    persist(RESULT / "checksums.json", {path.name: a.sha(path) for path in sorted(RESULT.iterdir())
                                      if path.name in {"budgets.csv", "clock.csv", "replay.csv", "reader.csv", "review.json"}})


if __name__ == "__main__":
    main()
