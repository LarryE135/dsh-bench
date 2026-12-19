"""Dispatch a fixed diagnostic sample via the original reader and verify its sealed receipts."""
import argparse
from pathlib import Path

from .lab import BASE, OUT, archive as a, persist, runtime
from .protocol import TIME_POLICY
from .clock import CLOCK_RULE
import respond


def sample(row):
    if row["track"] == "archive":
        return ((row["plugin"] == "reme" and row["job"] == "ob01" and row["limit"] == 256)
                or (row["plugin"] == "fish" and row["job"].startswith("nn") and row["limit"] == 256)
                or (row["plugin"] in {"dot", "brain", "memsearch"} and row["job"] == "nn01"))
    return row["job"] in {"xs01", "ob03"} and row["limit"] == 256


def inputs(name):
    source = "archive" if name == "clock" else name
    folder = OUT / source
    proof = a.read(folder / "manifest.json")
    assert proof["baseline"] == a.sha(BASE / "result/final-checksums.json")
    for key in ("slots", "payloads"):
        assert proof[key] == a.sha(folder / (key + ".json"))
    for file, value in proof["sources"].items():
        assert value == a.sha(Path(__file__).with_name(file))
    payloads = a.read(folder / "payloads.json")
    selected, mapping = {}, []
    for r in a.read(folder / "slots.json"):
        if not sample(r) or r["reason"] != "answer":
            continue
        key = r["request"]
        obj = payloads[key]
        assert a.digest(a.js(obj)) == key and set(obj) == {"temperature", "model", "messages"}
        assert obj["temperature"] == 0 and obj["model"] == a.MODEL
        assert [m["role"] for m in obj["messages"]] == ["system", "user"]
        assert obj["messages"][0]["content"].endswith(TIME_POLICY)
        if name != "archive":
            # Never change a previously sealed request in place, even for repeated inputs.
            system, user = obj["messages"]
            obj = dict(obj, messages=[dict(system, content=system["content"] + CLOCK_RULE), user])
            key = a.digest(a.js(obj))
        selected[key] = obj
        mapping.append(dict({field: r[field] for field in ("plugin", "job", "track", "qid", "limit")},
                            request=key))
    assert selected
    if source == "archive":
        assert len(mapping) == 29 + 65 + 3 * 8 * 2
    lock = a.read(a.R / "plan-lock.json")
    assert lock["transport"] == a.sha(a.R / "web_transport.mjs")
    assert lock["reader"] == a.sha(a.R / "answer.py")
    return dict(reader=a.MODEL, provider=respond.web.ROUTE, transport=lock["transport"],
                source=a.sha(folder / "manifest.json"), requests=selected, mapping=mapping)


def collect(name, execute):
    data = inputs(name)
    root = OUT / "reader" / name
    respond.B = OUT
    respond.setup(root)
    respond.c.ENV["DSH_T3_RUNTIME"] = runtime()
    respond.web.proxy = respond.proxy
    if execute:
        persist(respond.seed.PLAN, data)
        respond.seed.collect(data, 4)
    assert a.read(respond.seed.PLAN) == data
    result = respond.seed.seal(data)
    assert all(t.strip() for t in result.values())
    return data, result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=("archive", "clock", "replay"))
    parser.add_argument("--execute", action="store_true", help="Send gated synthetic prompts to the R2 reader")
    args = parser.parse_args()
    collect(args.name, args.execute)
