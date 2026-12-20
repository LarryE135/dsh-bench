"""Validate cross-session origin and order against the actual DSH transcript."""
from pathlib import Path

from .audit import add, package
from .lab import archive as a, fixture, OUT, persist
from .live import LOCAL
from .sessions import merge_reads
from .retest import Operation, check_receipt

# The original R3 capture script from 0328e02. Recheck its receipts under the
# same rules as a new capture without changing any historical file.
R3_SCRIPT_SHA256 = "404287a7061a9735a38e4dbab6fa01e6a28f800de934ae68f48f4b7ca83aa32c"

MULTI = [f"xs{i:02d}" for i in range(1, 13)]
LEGACY = ["ob03", "ob04", "ob05", "ob06"]
SAMPLE = {"meow": MULTI + LEGACY, "fish": MULTI + LEGACY, "rofm": MULTI + LEGACY,
          "neo4j": ["xs01", *LEGACY], "mnemon": ["xs01", "ob03"], "suzu": ["xs01", "ob03"]}


def verify(folder, s):
    meta = a.read(folder / "done.json")
    plugin, key, ns = meta["plugin"], meta["job"], meta["namespace"]
    assert folder.parent.name == plugin and folder.name.startswith(key + "-")
    assert meta["script"] in {a.sha(Path(__file__).with_name("live.py")), R3_SCRIPT_SHA256}
    assert meta["suite"] == a.digest(a.js(s)) and meta["pace"] == "burst"
    arm = plugin if plugin in {"neo4j", "mnemon", "suzu"} else "base"
    assert meta["bridge"] == a.sha(OUT / f"raw_{arm}.mjs")
    assert {"data.json", "reads.jsonl", "audit.jsonl", "begin.json"} <= meta["files"].keys()
    for relative, sha in meta["files"].items():
        assert a.sha(folder / relative) == sha
    assert all(meta[k] == v for k, v in a.read(folder / "begin.json").items())
    data = a.read(folder / "data.json")
    events, owners, sessions = data["events"], data["owners"], data["sessions"]
    assert set(owners) == {t["subject_id"] for t in s["turns"]}
    assert set(sessions) == {t["session_id"] for t in s["turns"]}
    for field in (sessions, owners):
        assert len(field) == len(set(field.values()))
    assert len(events) == len({e["turn_id"] for e in events})
    trace, reads = iter(a.jl(folder / "audit.jsonl")), iter(a.jl(folder / "reads.jsonl"))
    last, count = 0, 0

    def take(w, op, i, **kw):
        nonlocal last, count
        x = next(trace)
        assert x["w"] == w and x["op"] == op and x["i"] == i
        assert x["input"] == dict(namespace=ns, **kw)
        out = x["out"]
        check_receipt(plugin, key, Operation(i, w, op, kw), out)
        assert x["start"] >= last and x["seconds"] >= 0
        last = x["start"] + x["seconds"]
        count += int(op == "retrieve")
        return out

    history = {}
    for j, w in enumerate(sorted(owners.values())):
        instance = folder / "instances" / f"p{j}"
        before, after = [a.read(instance / f"health-{which}.json") for which in ("before", "after")]
        home = Path(before["home"])
        assert home == OUT / "homes" / f"{folder.name}-{plugin}-p{j}"
        assert before["nonce"] == after["nonce"] and before["home"] == after["home"]
        assert before["plugin"] == after["plugin"] == plugin
        assert a.read(home / "profiles/web/node_modules" / meta["profile"][1] / "package.json")["version"] == meta["profile"][2]
        prefix = f"mb-{a.digest(ns)[:10]}-{before['nonce']}-e1-"
        expected = {prefix + a.digest(a.js([w, e["session_id"]]))[:10] for e in events if e["subject_id"] == w}
        actual = {f.name for f in (home / "bridge-sessions").glob("*/mb-*") if f.is_dir()}
        assert actual == expected, (folder, w)
        if plugin == "mnemon":
            bodies = a.read(home / "mnemon-bridge-data/data/.dsh-memory-bodies.json")["bodies"]
            assert len(bodies) == 1 and bodies[0]["active"] is True
        history[w] = []
        take(w, "reset", 0)

    checked = []
    for i, (t, event) in enumerate(zip(s["turns"], events, strict=True), 1):
        w, sid = owners[t["subject_id"]], sessions[t["session_id"]]
        assert event == dict(subject_id=w, session_id=sid, turn_id=event["turn_id"],
                             logical_time=t["logical_time"], speaker=t["speaker"], text=t["text"], metadata={})
        take(w, "ingest", i, **event)
        history[w] = [sid, *(k for k in history[w] if k != sid)]
        if i % 5 == 0:
            take(w, "maintain", i, subject_id=w, session_id=sid, logical_time=t["logical_time"])
        for q in s["questions"]:
            if q["cutoff_turn"] != i:
                continue
            user = owners[q["subject_id"]]
            target = sessions[q["session_id"]] if "session_id" in q else history[user][0]
            assert target in history[user]
            targets = [target]
            if plugin in LOCAL:
                targets.extend(k for k in history[user] if k != target)
            parts = [take(user, "retrieve", i, subject_id=user, session_id=k,
                          query=q["question"], budget_tokens=256) for k in targets]
            row = next(reads)
            assert row["qid"] == q["qid"] and row["sessions"] == targets and row["owner"] == user
            assert parts[0] == row["out"]
            if plugin in LOCAL:
                assert row["assisted"] == {"chunks": merge_reads(parts, user)}
            checked.append((q, row))
    assert next(trace, None) is None and next(reads, None) is None and len(checked) == len(s["questions"])
    return checked, dict(plugin=plugin, job=key, nonce=ns, proof=a.sha(folder / "done.json"),
                         sessions=len(sessions), owners=len(owners), writes=len(events),
                         reads=count, questions=len(checked), seconds=meta["seconds"])


def rebuild():
    rows, requests, jobs = [], {}, []
    for plugin, keys in SAMPLE.items():
        for key in keys:
            folder = OUT / "live" / plugin / (key + "-a1")
            s = fixture(key)
            checked, job = verify(folder, s)
            jobs.append(job)
            for q, row in checked:
                add(rows, requests, plugin, key, s, q, row, "direct")
                if "assisted" in row:
                    add(rows, requests, plugin, key, s, q, dict(owner=row["owner"], out=row["assisted"]), "assisted")
    assert len(jobs) == len({job["nonce"] for job in jobs})
    persist(OUT / "jobs.json", jobs)
    package(rows, requests, "replay")


if __name__ == "__main__":
    rebuild()
