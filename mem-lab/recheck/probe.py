"""Targeted 61-session scope test. No questions, answer keys or R2 inputs are replayed."""
import secrets
from pathlib import Path

from .lab import archive as a, OUT, run, runtime


def smoke():
    run.B = OUT
    run.setup("mnemon")
    run.c.ENV["DSH_T3_RUNTIME"] = runtime()
    assert a.sha(run.c.BRIDGE) == a.read(OUT / "bridges.json")["raw_mnemon.mjs"]["built"]
    folder = OUT / "probes" / "mnemon61"
    folder.mkdir(parents=True, exist_ok=False)
    ns = a.random_id("n")
    owner = a.random_id("u")
    sessions = [a.random_id("s") for _ in range(61)]
    marker = "山岚" + str(1000 + secrets.randbelow(9000))
    instance = folder / "instances/p0"
    audit = folder / "audit.jsonl"
    with run.plug("mnemon", instance) as call:
        def send(op, **kw):
            res = call(op, namespace=ns, **kw)
            a.log(audit, dict(op=op, args=kw, response=res))
            return res

        assert send("reset").get("ok")
        event = send("ingest", subject_id=owner, session_id=sessions[0], turn_id=a.random_id("t"),
                     logical_time="2026-06-01T09:00:00+08:00", speaker="user", metadata={},
                     text=f"请长期记住，我的徒步俱乐部会员代号是{marker}。")
        assert event.get("ok") and not event.get("skipped")
        hits = []
        for sid in sessions:
            query = dict(session_id=sid, query="我的徒步俱乐部会员代号是什么？", budget_tokens=256)
            answer = send("retrieve", subject_id=owner, **query)
            assert all(c.get("subject_id") == owner for c in answer["chunks"])
            hits.append(any(marker in c["text"] for c in answer["chunks"]))
        denied = send("retrieve", subject_id=a.random_id("u"), **query)
        assert denied.get("http") == 500 and "one owner" in denied["error"] and not denied.get("chunks")
        denied_ns = call("retrieve", namespace=a.random_id("n"), subject_id=owner, **query)
        assert denied_ns.get("http") == 500 and "invalid replay scope" in denied_ns["error"]
        a.log(audit, dict(op="foreign_namespace", response=denied_ns))
        h = a.read(instance / "health-before.json")
        home = Path(h["home"])
        catalog = home / "mnemon-bridge-data/data/.dsh-memory-bodies.json"
        bodies = a.read(catalog)["bodies"]
        assert len(bodies) == 1 and bodies[0]["active"] is True
        folders = {f.name for f in (home / "bridge-sessions").glob("*/mb-*") if f.is_dir()}
        prefix = "mb-" + a.digest(ns)[:10] + "-" + h["nonce"] + "-e1-"
        assert folders == {prefix + a.digest(a.js([owner, sid]))[:10] for sid in sessions}
    result = dict(sessions=len(folders), writes=1, reads=len(hits), active_spaces=len(bodies),
                  first_hit=hits[0], other_hits=sum(hits[1:]), last_hit=hits[-1],
                  foreign_subject_blocked=True, foreign_namespace_blocked=True,
                  bridge=a.sha(run.c.BRIDGE), catalog=a.sha(catalog), audit=a.sha(audit))
    a.save(folder / "result.json", result)
    print(result)


if __name__ == "__main__":
    smoke()
