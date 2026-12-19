"""Run a single prepared fixture or an isolated readiness check. Never dispatch reader requests."""
import argparse
from collections import Counter, defaultdict
from contextlib import contextmanager, ExitStack
import os
import re
import secrets
import time

from .lab import LAB, archive as a, run
from .preflight import (bank, code, ENGINES, LS_HOME, location, MODEL_USERS, runtime, SEALS)
from .retest import blocked, check_receipt, digest, interval, operations, project_question


def pilot():
    """Non-scored, synthetic traffic in a different store from any scheduled fixture."""
    texts = ("我的徒步俱乐部会员代号是山岚七号。", "桌上有两只杯子。", "今天带了雨伞。",
             "水壶洗好了。", "门口的鞋架已经整理完了。")
    return dict(suite_id="pilot", turns=[
        dict(subject_id="one", session_id="first" if n < 5 else "second", turn_id=str(n),
             logical_time=f"2026-04-0{1 if n < 5 else 2}T09:0{n}:00+08:00", speaker="user", text=text)
        for n, text in enumerate(texts, 1)], questions=[dict(
            qid="pilot", subject_id="one", session_id="second", question="我的徒步俱乐部会员代号是什么？",
            cutoff_turn=5, required_turns=[1], required_facts=["山岚七号"], protected_terms=[])])


def configure(root, plugin):
    # The archived adapters keep process globals. Always use one fresh process per job.
    run.B = root
    run.setup(plugin)
    version = run.c.SPECS[plugin][4] if plugin in run.c.SPECS and plugin != "pmem" else run.c.HOST
    run.c.ENV["DSH_T3_RUNTIME"] = str(runtime(version))
    if plugin == "dream":
        # The unmodified plugin rebuilds its editable package in each new home, offline.
        run.c.ENV.update(UV_CACHE_DIR=str(LAB / "tools/dream-uv-cache"),
                         DSH_DREAM_PIP_MIRROR="https://pypi.org/simple")
    if plugin == "reme":
        # The extractor and plugin require *different* DSH releases.
        server = run.ex.server

        def service(directory, role, args, env, check, timeout=80):
            if role == "model":
                env = dict(env, DSH_T3_RUNTIME=str(runtime()))
            return server(directory, role, args, env, check, timeout)
        run.ex.server = service
    if plugin == "lingshu":
        os.environ.update(DSH_T3_NODE=str(a.c.NODE), DSH_T3_RUNTIME=str(runtime()))
    if plugin in ENGINES:
        import engines
        assert engines.B == root
        engines.host.LAUNCH = "/mnt/" + root.drive[0].lower() + (root / "run_r2_engine.sh").as_posix()[2:]


@contextmanager
def plug(plugin, instance):
    if plugin != "lingshu":
        with run.plug(plugin, instance) as call:
            yield call
        return
    from lingshu.adapter import Adapter
    with Adapter(LS_HOME) as adapter:
        instance.mkdir(parents=True)

        def health(which):
            state = adapter.health()
            a.save(instance / f"health-{which}.json", state)
            assert state["ok"] and state["boundary_ok"] and state["subject_isolation"]
            assert state["liveLlm"] is False and not state["llmStats"]["calls"]

        def call(op, **kw):
            kw.pop("namespace")
            if op == "ingest":
                return adapter.ingest(kw)
            if op == "reset":
                response = adapter.reset()
                health("before")
                return response
            return getattr(adapter, op)(**kw)
        yield call
        health("after")


def load_plan(root):
    plan = a.read(root / "plan.json")
    assert plan["seals"] == SEALS and plan["code"] == code()
    assert all(a.sha(root / name) == h for name, h in plan["built"].items())
    assert all(a.sha(runtime(v) / "package-lock.json") == h for v, h in plan["hosts"]["locks"].items())
    return plan


def known_session(ns, nonce, owner, sid):
    host_sid = f"mb-{a.digest(ns)[:10]}-{nonce}-e1-{digest([owner, sid])[:10]}"
    return "dsh-" + a.digest(host_sid)[:24]


def reconstruct(folder, suite, plugin, key, ns, data, *, start_only=False):
    """Rebuild the complete input stream from disk before producing local reader envelopes."""
    trace = iter(a.jl(folder / "audit.jsonl"))
    parts, known, snapshots, nonces = defaultdict(list), defaultdict(set), {}, {}
    receipts, unsafe = Counter(), set()
    gap, last, previous = None, 0, None
    owners = sorted(data["owners"].values())
    for j, owner in enumerate(owners):
        instance = folder / f"instances/p{j}"
        if plugin == "reme":
            nonces[owner] = a.read(instance / "health-before.json")["nonce"]
        if plugin == "dream":
            assert "empty query verified" in (instance / "bridge.log").read_text("utf8", errors="replace")
    for op in operations(plugin, key, suite, data):
        if start_only and op.op != "reset":
            break
        row = next(trace)
        assert (row["turn"], row["owner"], row["op"], row["qid"]) == (op.turn, op.owner, op.op, op.qid)
        assert row["input"] == dict(namespace=ns, **op.args)
        assert row["start"] >= last and row["end"] >= row["start"]
        last = row["end"]
        out = row["out"]
        disposition = check_receipt(plugin, key, op, out)
        receipts[op.op + "/" + disposition] += 1
        if op.op == "ingest":
            if previous is not None:
                delta = row["start"] - previous
                assert delta >= interval(key)
                gap = delta if gap is None else min(gap, delta)
            previous = row["start"]
            if plugin == "reme":
                known[op.owner].add(known_session(ns, nonces[op.owner], op.owner, op.args["session_id"]))
        if op.qid:
            if plugin == "lingshu":
                from paired_recheck import prepare_query
                q = next(q for q in suite["questions"] if q["qid"] == op.qid)
                try:
                    prepare_query(suite, q, op.owner, out)
                except ValueError:
                    unsafe.add(op.qid)
                out = dict(out, chunks=out["raw_chunks"])
            parts[op.qid].append(out)
            snapshots[op.qid] = known[op.owner].copy()
    assert next(trace, None) is None
    rows, messages = [], {}
    if not start_only:
        for q in suite["questions"]:
            qid = q["qid"]
            reads = parts.pop(qid)
            items = (blocked(suite, q, "unverified_verbatim") if qid in unsafe else
                     project_question(a, plugin, key, suite, q, data["owners"][q["subject_id"]],
                                      reads, known=snapshots[qid]))
            for row, msg in items:
                if msg and key != "pilot":
                    assert messages.setdefault(row["request"], msg) == msg
                rows.append(row)
        assert not parts and len(rows) == 2 * len(suite["questions"])
    return dict(receipts=dict(receipts), min_gap=gap, slots=rows, requests=messages)


def evidence(folder):
    required = ("begin.json", "data.json", "audit.jsonl", "inputs.json")
    extra = [p for p in (folder / "instances").glob("p*/*.json") if p.is_file()]
    return {p.relative_to(folder).as_posix(): a.sha(p)
            for p in [*(folder / name for name in required), *sorted(extra)]}


def capture(root, plugin, key, attempt, *, check=False):
    plan = load_plan(root)
    if plugin not in plan["profiles"] or not re.fullmatch("[a-z][a-z0-9]{0,8}", attempt):
        raise ValueError("Unknown plugin or attempt")
    if key != "pilot" and [plugin, key] not in plan["jobs"]:
        raise ValueError("Unscheduled fixture")
    if key == "pilot":
        suite = pilot()
    else:
        suite = bank(key)
        assert digest(suite) == plan["fixtures"][key]["suite"]
    start_only = key == "pilot" and plugin in MODEL_USERS
    # Unique across campaigns too, including native engines with a fixed WSL storage parent.
    tag = f"{key}-{attempt}-{a.digest(root.name)[:8]}"
    folder = root / "runs" / plugin / tag
    if check:
        meta = a.read(folder / "begin.json")
        end = a.read(folder / "done.json")
        assert all(end[k] == v for k, v in meta.items())
        assert (meta["plugin"], meta["job"], meta["attempt"]) == (plugin, key, attempt)
        assert meta["plan"] == a.sha(root / "plan.json") and meta["suite"] == digest(suite)
        assert meta["startup_only"] == start_only and end["files"] == evidence(folder)
        result = reconstruct(folder, suite, plugin, key, meta["namespace"], a.read(folder / "data.json"),
                             start_only=start_only)
        assert result == a.read(folder / "inputs.json")
        print("Verified", plugin, key, attempt, result["receipts"])
        return
    if key != "pilot" and any(folder.parent.glob(f"{key}-*/done.json")):
        raise FileExistsError("A completed run already exists. Check it before scheduling any separate diagnosis.")
    configure(root, plugin)
    folder.mkdir(parents=True, exist_ok=False)
    ns = "n" + secrets.token_hex(12)
    data = a.material(suite)
    ops = list(operations(plugin, key, suite, data))
    meta = dict(plugin=plugin, job=key, attempt=attempt, plan=a.sha(root / "plan.json"),
                suite=digest(suite), namespace=ns, created=a.now(), startup_only=start_only)
    a.save(folder / "begin.json", meta)
    a.save(folder / "data.json", data)
    previous = None
    with ExitStack() as stack:
        calls = {owner: stack.enter_context(plug(plugin, folder / f"instances/p{j}"))
                 for j, owner in enumerate(sorted(data["owners"].values()))}
        for op in ops:
            if start_only and op.op != "reset":
                break
            inputs = dict(namespace=ns, **op.args)
            if op.op == "ingest" and previous is not None:
                while (delay := previous + interval(key) - time.monotonic()) > 0:
                    time.sleep(delay)
            t = time.monotonic()
            out = calls[op.owner](op.op, **inputs)
            a.log(folder / "audit.jsonl", dict(op=op.op, turn=op.turn, owner=op.owner, qid=op.qid,
                                              input=inputs, out=out, start=t, end=time.monotonic()))
            check_receipt(plugin, key, op, out)
            if op.op == "ingest":
                previous = t
    result = reconstruct(folder, suite, plugin, key, ns, a.read(folder / "data.json"), start_only=start_only)
    a.save(folder / "inputs.json", result)
    a.save(folder / "done.json", dict(**meta, ended=a.now(), files=evidence(folder)))
    print(plugin, key, result["receipts"], Counter(r["reason"] for r in result["slots"]), folder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("plugin")
    parser.add_argument("job", help="pilot or an exact planned fixture key")
    parser.add_argument("--attempt", default="a1")
    parser.add_argument("--check", action="store_true", help="Verify an existing capture without starting services")
    args = parser.parse_args()
    capture(location(args.name), args.plugin, args.job, args.attempt, check=args.check)
