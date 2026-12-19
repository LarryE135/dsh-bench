"""Reconstruct both reader budgets from the exact captures selected in the sealed run."""
from collections import Counter, defaultdict
from pathlib import Path

from .lab import archive as a, BASE, OUT, persist
from .protocol import project
from .notes import split_pages
from note_proof import derive


def seals():
    counts = []
    for root in (BASE / "result", a.R):
        sums = a.read(root / "result/final-checksums.json" if root == a.R else root / "final-checksums.json")
        for name, expected in sums.items():
            assert a.sha(root / name) == expected, name
        counts.append(len(sums))
    return counts


def records():
    from evidence_matrix import reference
    ref = {r["job"]: r for r in reference()[0]}
    originals = {(r["plugin"], r["job"], r["qid"]): r for r in a.csvdata(BASE / "result/items.csv")}
    seen = set()
    for job in a.csvdata(BASE / "result/jobs.csv"):
        plugin, key = job["plugin"], job["job"]
        s = a.JOBS[key][3]
        path = Path(job["location"])
        if plugin == "lingshu":
            rec = ref[key]
            assert path == a.R / rec["record"]
        else:
            assert path == BASE / "runs" / plugin / job["record"]
            rec, messages = a.verified(path)
            cached = a.read(BASE / "verified" / plugin / (path.name + ".json"))
            assert cached == dict(capture=rec, requests=messages)
            trace = a.jl(path / "audit.jsonl")
            data = a.read(path / "data.json")
        assert rec["proof"] == job["proof"] and rec["record"] == job["record"]
        reads = {x["qid"]: x for x in a.jl(path / "reads.jsonl")}
        for q, slot in zip(s["questions"], rec["slots"], strict=True):
            uid = plugin, key, q["qid"]
            assert uid not in seen and q["qid"] == slot["qid"]
            seen.add(uid)
            original = originals[uid]
            assert original["reason"] == slot["reason"] and original["request"] == (slot["request"] or "")
            x = reads[q["qid"]]
            if plugin == "lingshu":
                x = dict(owner=x["owner"], out=dict(chunks=x["result"]["raw_chunks"]))
            elif plugin == "reme" and any(c.get("subject_id") is None for c in x["out"]["chunks"]):
                x, _ = derive(BASE, a.read, path, rec["nonce"], data["owners"], x, trace[:x["row"]])
                if any(c.get("subject_id") is None for c in x["out"]["chunks"]):
                    dest = OUT / "provenance" / path.name
                    x, proof = split_pages(a, BASE, dest, path, data, rec["nonce"], x, trace[:x["row"]])
                    persist(dest / (a.digest(q["qid"]) + ".json"), proof)
            yield plugin, key, s, q, x, slot
    assert len(seen) == len(originals) == 4600


def add(rows, requests, plugin, key, s, q, x, track, old=None):
    for metrics, msg in project(a, s, q, x, plugin, failure=bool(old and "execution" in old["reason"])):
        if old and metrics["limit"] == a.LIMIT:
            assert metrics["before"] == old["before"] and metrics["tokens"] == old["budget"]
            assert metrics["raw_exact"] == old["raw_exact"] and metrics["context_exact"] == old["prompt_exact"]
            if old["reason"] == "answer" and old["request"]:
                # No changed role, question, window or memory except for the time instruction.
                assert msg is not None, (plugin, key, q["qid"], metrics["reason"])
                rebuilt = a.request_payload(q["question"], a.frame(a.normalize_meta(a.cut(
                    "\n".join(c["text"].strip() for c in x["out"]["chunks"]))), a.subject_turns(s, q)), a.MODEL)
                assert a.digest(a.js(rebuilt)) == old["request"]
                assert msg["messages"][1] == rebuilt["messages"][1]
        if msg and not key.startswith("cn"):
            assert requests.setdefault(metrics["request"], msg) == msg
        elif key.startswith("cn"):
            metrics["request"] = None
        rows.append(dict(plugin=plugin, job=key, track=track, qid=q["qid"],
                         positive=bool(q["required_facts"]), old_reason=old["reason"] if old else None,
                         **metrics))


def package(rows, requests, name):
    folder = OUT / name
    persist(folder / "slots.json", rows)
    persist(folder / "payloads.json", requests)
    persist(folder / "manifest.json", dict(
        slots=a.sha(folder / "slots.json"), payloads=a.sha(folder / "payloads.json"),
        sources={p.name: a.sha(p) for p in [Path(__file__), Path(__file__).with_name("protocol.py")]},
        baseline=a.sha(BASE / "result/final-checksums.json")))
    print(name, len(rows), "slots", len(requests), "unique payloads", Counter(x["reason"] for x in rows))


def rebuild():
    a.spec()
    print("Archive checksums", seals(), flush=True)
    rows, requests = [], {}
    for plugin, key, s, q, x, slot in records():
        add(rows, requests, plugin, key, s, q, x, "archive", slot)
    changes = Counter((r["plugin"], r["job"], r["old_reason"], r["reason"]) for r in rows
                      if (r["reason"] == "answer") != (r["old_reason"] == "answer"))
    print("Eligibility changes", changes, flush=True)
    assert changes == {("reme", "ob01", "unsafe_infrastructure", "answer"): 2 * 17,
                       ("reme", "ob01", "unattributed+unsafe_infrastructure", "answer"): 2 * 12}, changes
    package(rows, requests, "archive")
    summary = defaultdict(Counter)
    for r in rows:
        if r["job"].startswith("nn") and r["positive"]:
            assert r["reason"] == "answer"
            c = summary[r["plugin"]]
            c[str(r["limit"])] += r["memory_exact"]
            if r["limit"] == 256:
                c["raw"] += r["raw_exact"]
                c["n"] += 1
    assert len(summary) == 20 and all(c["n"] == 61 for c in summary.values())
    persist(OUT / "coverage.json", summary)
    print(dict(summary))


if __name__ == "__main__":
    rebuild()
