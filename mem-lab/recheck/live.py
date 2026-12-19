"""Real DSH replay. One process per fresh fixture, unmodified R2 installs and services."""
import argparse
from contextlib import ExitStack
from pathlib import Path
import re
import secrets
import subprocess
import time

from .lab import archive as a, BASE, OUT, run, fixture, runtime, persist
from .sessions import bridge_source, merge_reads

LOCAL = ("fish", "rofm", "suzu")
PLUGINS = (*LOCAL, "neo4j", "mnemon", "meow")


def prepare():
    a.spec()
    OUT.mkdir(exist_ok=True)
    sources = {}
    for name in ("lab_paths.mjs", "web_transport.mjs", "engine_transport.mjs", "neo_transport.mjs",
                 "shims/rofm-shim/index.js", "shims/rofm-shim/package.json"):
        sources[name] = (BASE / name).read_bytes()
    for arm in ("base", "mnemon", "neo4j", "suzu"):
        name = f"raw_{arm}.mjs"
        sources[name] = bridge_source((BASE / name).read_text(encoding="utf8"), arm).encode()
    for name, body in sources.items():
        dest = OUT / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if not dest.exists():
            with dest.open("xb") as f:
                f.write(body)
        assert dest.read_bytes() == body, name
        if name.endswith(".mjs"):
            subprocess.run([a.c.NODE, "--check", dest], check=True)
    persist(OUT / "bridges.json", {name: {"source": a.sha(BASE/name), "built": a.sha(OUT/name)}
                                  for name in sources})
    persist(OUT / "multiday.json", {"suites": [fixture(f"xs{i:02d}") for i in range(1, 13)]})


def replay(plugin, key, attempt):
    if plugin not in PLUGINS or not re.fullmatch(r"(?:xs(?:0[1-9]|1[0-2])|ob0[1-6])", key):
        raise ValueError("Unexpected plugin or job")
    if not re.fullmatch("[a-z][a-z0-9]{0,10}", attempt):
        raise ValueError("Invalid attempt name")
    s = fixture(key)
    run.B = OUT
    run.setup(plugin)
    for name, pair in a.read(OUT / "bridges.json").items():
        assert pair == {"source": a.sha(BASE/name), "built": a.sha(OUT/name)}
    version = run.c.SPECS[plugin][4]
    run.c.ENV["DSH_T3_RUNTIME"] = runtime(version)
    folder = OUT / "live" / plugin / f"{key}-{attempt}"
    folder.mkdir(parents=True, exist_ok=False)
    ns = "n" + secrets.token_hex(12)
    data = a.material(s)
    start = dict(plugin=plugin, job=key, profile=run.c.SPECS[plugin], schema=1,
                 bridge=a.sha(run.c.BRIDGE), script=a.sha(Path(__file__)), suite=a.digest(a.js(s)),
                 namespace=ns, when=a.now(), pace="burst", sessions="explicit")
    a.save(folder / "begin.json", start)
    a.save(folder / "data.json", data)
    calls, seen = {}, {}
    t0 = time.monotonic()

    def send(owner, op, index, **args):
        inputs = dict(namespace=ns, **args)
        t = time.monotonic()
        res = calls[owner](op, **inputs)
        a.log(folder / "audit.jsonl", dict(w=owner, op=op, i=index, input=inputs, out=res,
                                          start=t-t0, seconds=time.monotonic()-t))
        if res.get("ok") is False or res.get("error") or res.get("pending"):
            raise RuntimeError(f"Unsuccessful {op} at turn {index}, see audit log")
        return res

    with ExitStack() as stack:
        for j, owner in enumerate(sorted(data["owners"].values())):
            calls[owner] = stack.enter_context(run.plug(plugin, folder / "instances" / f"p{j}"))
            if not send(owner, "reset", 0).get("ok"):
                raise ValueError("Reset unavailable")
            seen[owner] = []
        for i, turn in enumerate(data["events"], 1):
            owner, sid = turn["subject_id"], turn["session_id"]
            send(owner, "ingest", i, **turn)
            seen[owner] = [sid] + [old for old in seen[owner] if old != sid]
            if i % 5 == 0:
                send(owner, "maintain", i, subject_id=owner, session_id=sid, logical_time=turn["logical_time"])
            for q in s["questions"]:
                if q["cutoff_turn"] != i:
                    continue
                who = data["owners"][q["subject_id"]]
                active = data["sessions"][q["session_id"]] if "session_id" in q else seen[who][0]
                if active not in seen[who]:
                    raise ValueError("Unknown question session")
                targets = [active]
                if plugin in LOCAL:
                    targets += [old for old in seen[who] if old != active]
                reads = [send(who, "retrieve", i, subject_id=who, session_id=target,
                              query=q["question"], budget_tokens=a.LIMIT) for target in targets]
                record = dict(owner=who, qid=q["qid"], sessions=targets, out=reads[0])
                if plugin in LOCAL:
                    record["assisted"] = dict(chunks=merge_reads(reads, who))
                a.log(folder / "reads.jsonl", record)
            print(a.now(), plugin, key, i, "/", len(data["events"]), flush=True)
    assert len(s["questions"]) == len(a.jl(folder / "reads.jsonl"))
    a.save(folder / "done.json", dict(**start, done=a.now(), seconds=time.monotonic()-t0,
           files={str(p.relative_to(folder)): a.sha(p) for p in folder.rglob("*") if p.is_file()}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plugin", choices=("prepare", *PLUGINS))
    parser.add_argument("jobs", nargs="*")
    parser.add_argument("--attempt", default="a1")
    args = parser.parse_args()
    if args.plugin == "prepare":
        prepare()
    elif len(args.jobs) == 1:
        replay(args.plugin, args.jobs[0], args.attempt)
    else:
        parser.error("Supply one fixture per process")
