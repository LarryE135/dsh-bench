"""P1 capture-to-verdict pipeline. 'send' alone can start the answer model."""
import argparse
from collections import Counter
from pathlib import Path
import random
import secrets

from .campaign import completed, verify
from .capture import verify_capture
from .diagnostics import diagnostics, paired_withdrawal
from .lab import archive as a, persist
from .panel import packets, resolve, review_item, scores, verify_votes
from .preflight import bank, location, runtime
from .retest import digest
import respond


def resolve_capture(root, plan, plugin, key, base_cache):
    amend = plan.get("amendment")
    job_id = f"{plugin}/{key}"
    if amend and job_id in amend["inherited"]:
        if "base" not in base_cache:
            base_root = location(amend["base_name"])
            assert a.sha(base_root / "plan.json") == amend["base_plan"]
            assert a.sha(base_root / "seal.json") == amend["base_seal"]
            base_cache["base"] = (base_root, a.read(base_root / "plan.json"))
        base_root, base_plan = base_cache["base"]
        meta = amend["inherited"][job_id]
        folder = base_root / "runs" / plugin / meta["folder"]
        assert folder.resolve().is_relative_to(base_root) and a.sha(folder / "done.json") == meta["done_sha"], job_id
        return base_root, base_plan, folder
    folder = completed(root, plugin, key)
    if folder is None:
        raise ValueError(f"Missing capture {plugin}/{key}")
    return root, plan, folder


def slots(root, plan):
    base_cache = {}
    for plugin, key in plan.get("all_jobs", plan["jobs"]):
        cap_root, cap_plan, folder = resolve_capture(root, plan, plugin, key, base_cache)
        suite = bank(key)
        assert digest(suite) == plan["fixtures"][key]["suite"]
        done = a.read(folder / "done.json")
        data = verify_capture(cap_root, cap_plan, folder, plugin, key, done["attempt"], suite)
        assert len(data["slots"]) == plan["fixtures"][key]["slots"]
        proof = a.sha(folder / "done.json")
        for item in data["slots"]:
            yield dict(plugin=plugin, job=key, proof=proof, **item), data["requests"].get(item["request"])


def request_groups(root, plan, notice):
    if notice:
        pairs = a.read(root / "notice.json")
        assert len(pairs) == plan["notice"]["pairs"]
        for repeat in range(plan["notice"]["repetitions"]):
            rows = []
            for pair in pairs:
                for variant in ("original", "without"):
                    msg = pair[variant]
                    info = {name: pair[name] for name in ("qid", "job", "review_context", "group")}
                    rows.append((dict(**info, variant=variant, repeat=repeat+1, request=digest(msg),
                                      proof=plan["built"]["notice.json"]), msg))
            assert len({r["request"] for r, _ in rows}) == len(rows)
            yield rows
    else:
        rows = list(slots(root, plan))
        assert len(rows) == sum(plan["slots"].values())
        yield rows


def make_batches(root, plan, base, notice):
    batches, blocked = [], []
    for i, records in enumerate(request_groups(root, plan, notice)):
        messages, mapping = {}, []
        for row, msg in records:
            h = row["request"]
            if h is None:
                assert row["reason"] != "answer" and msg is None
                blocked.append(row)
                continue
            assert digest(msg) == h and set(msg) == {"model", "temperature", "messages"}
            assert [m["role"] for m in msg["messages"]] == ["system", "user"]
            assert msg["temperature"] == 0 and msg["model"] == a.MODEL
            assert messages.setdefault(h, msg) == msg
            mapping.append(row)
        order = sorted(messages)
        random.Random(20261220 + i).shuffle(order)
        for start in range(0, len(order), 200):
            keys = order[start:start+200]
            batch = base / "reader" / f"b{len(batches)+1:03d}"
            # Immutable content-addressed source plus an exact batch-local wrapper.
            wrapper = batch / "wrapper.py"
            code = Path(__file__).read_bytes()
            if not wrapper.exists():
                wrapper.parent.mkdir(parents=True, exist_ok=True)
                with wrapper.open("xb") as f:
                    f.write(code)
            assert wrapper.read_bytes() == code
            assert a.sha(wrapper) == plan["code"][str(Path(__file__).resolve())]
            obj = dict(reader=a.MODEL, provider=respond.web.ROUTE, transport=a.sha(a.R / "web_transport.mjs"),
                       seed=a.sha(a.R / "answer.py"), plan=a.sha(root / "plan.json"),
                       wrapper=a.sha(wrapper), seal=a.sha(root / "seal.json"), batch=batch.name,
                       requests={h: messages[h] for h in keys},
                       mapping=[s for s in mapping if s["request"] in keys])
            persist(batch / "cohorts/public/requests.json", obj)
            batches.append((batch, obj))
    persist(base / "blocked.json", blocked)
    manifests = {batch.name: a.sha(batch / "cohorts/public/requests.json") for batch, _ in batches}
    assert {p.name for p in (base / "reader").glob("b*")} == set(manifests)
    persist(base / "index.json", dict(manifests=manifests, blocked=a.sha(base / "blocked.json")))
    return batches


def collect(root, batches, send, limit):
    """Archived reader handles retry/session accounting. Only explicitly requested batches run."""
    respond.B = root
    respond.c.ENV["DSH_T3_RUNTIME"] = str(runtime())
    respond.web.proxy = respond.proxy
    ids, answers = set(), {}
    for folder, data in batches:
        respond.setup(folder)
        if not (folder / "responses.json").exists():
            if not send or limit < 1 or (root / "STOP").exists():
                continue
            verify(root)
            assert a.read(respond.seed.PLAN) == data
            assert data["wrapper"] == a.sha(folder / "wrapper.py") == a.sha(Path(__file__))
            respond.seed.collect(data, 4)
            limit -= 1
        texts = respond.seed.seal(data)
        for h, text in texts.items():
            record = a.read(folder / "answers" / f"{h}.json")
            response_id = record["response"]["id"]
            assert response_id not in ids and text.strip()
            ids.add(response_id)
            answers[folder.name, h] = text
    return answers


def material(batches, answers):
    items, rows = {}, []
    for folder, data in batches:
        responses = a.sha(folder / "responses.json")
        for row in data["mapping"]:
            h = row["request"]
            suite = bank(row["job"])
            q, = [q for q in suite["questions"] if q["qid"] == row["qid"]]
            key, item = review_item(suite, q, row, data["requests"][h], answers[folder.name, h])
            assert items.setdefault(key, item) == item
            rows.append(dict(row, batch=folder.name, response_seal=responses, key=key))
    return items, rows


def ballot_stage(base, items, rows, action, reviewers):
    secret = base / "private/seed.json"
    if not secret.is_file():
        a.save(secret, secrets.token_hex(24))
    seed = a.read(secret)
    votes, page_index = {"A": {}, "B": {}}, {}
    persist(base / "private/bindings.json", rows)
    for role, page, keys in packets(items, seed):
        name = role + "/" + page["packet"] + ".json"
        path = base / "pages" / name
        persist(path, page)
        page_index[name] = dict(keys=keys, sha=a.sha(path))
        if action != "review":
            ballot = base / "votes" / name
            result = verify_votes(page, keys, a.read(ballot), expected_reviewer=reviewers[role])
            assert not (result.keys() & votes[role].keys())
            votes[role].update(result)
            page_index[name]["vote"] = a.sha(ballot)
    print(len(items), "review units", len(page_index), "pages")
    if action == "review":
        return None
    submitted = {p.relative_to(base / "votes").as_posix() for p in (base / "votes").rglob("*.json")}
    if submitted != set(page_index):
        raise ValueError("Unexpected ballots")
    all_votes = dict(index=a.sha(base / "index.json"), bindings=a.sha(base / "private/bindings.json"),
                     pages=page_index, votes=votes)
    lock = base / "private/locked.json"
    if action == "lock":
        resolve(votes, {})
        persist(lock, all_votes)
    assert a.read(lock) == all_votes
    _, conflicts = resolve(votes, {})
    persist(base / "private/disputes.json",
            {k: dict(**case, evidence=items[k]) for k, case in conflicts.items()})
    print(len(conflicts), "disputes")
    if action == "lock":
        return None
    decisions = a.read(base / "private/decisions.json") if conflicts else {}
    final, missing = resolve(votes, decisions)
    if missing:
        raise ValueError(f"{len(missing)} disputes still open")
    return dict(lock=a.sha(lock), decisions=decisions, final=final)


def report(root, base, plan, rows, answers, adjudication, notice):
    verdicts = adjudication["final"]
    result = dict(plan=a.sha(root / "plan.json"), scope=plan["scope"], **adjudication)
    if notice:
        result["notice"] = [dict(row, verdict=verdicts[row["key"]]) for row in rows]
    else:
        rows = rows + a.read(base / "blocked.json")
        all_jobs = plan.get("all_jobs", plan["jobs"])
        expected = Counter((plugin, job, q["qid"], limit)
                           for plugin, job in all_jobs if plan["fixtures"][job]["reader"]
                           for q in bank(job)["questions"] for limit in plan["budgets"])
        actual = Counter((r["plugin"], r["job"], r["qid"], r["limit"]) for r in rows)
        if actual != expected:
            raise ValueError("Incomplete or duplicate question slots")
        field = "xs" if plan["scope"] == "full" else "xs_supplement"
        result[field] = scores(rows, verdicts, scope=plan["scope"])
        by_request = {h: answer for (_, h), answer in answers.items()}
        assert len(by_request) == len(answers)
        result["tracks"] = {}
        for row in rows:
            name = f"{row['job'][:2]}/{row['plugin']}/{row['limit']}"
            counts = result["tracks"].setdefault(name, Counter())
            counts[verdicts[row["key"]] if row["request"] else "blocked"] += 1
        measures, base_cache = {}, {}
        for plugin, key in all_jobs:
            _, _, folder = resolve_capture(root, plan, plugin, key, base_cache)
            data = a.read(folder / "inputs.json")
            diag = data["diagnostics"]
            if key in ("xs06", "xc06", "nh06"):
                diag = diagnostics(bank(key), plugin, key, a.jl(folder / "audit.jsonl"), data, by_request,
                                   metadata_field=a.field)
            if (folder / "storage.json").exists():
                diag["storage"] = a.read(folder / "storage.json")
            measures[f"{plugin}/{key}"] = dict(proof=a.sha(folder / "done.json"), **diag)
        result["withdrawal"] = {p: paired_withdrawal(measures[p+"/xs06"], measures[p+"/xc06"])
                                for p in plan["profiles"]}
        if "amendment" in plan:
            amend = plan["amendment"]
            result["amendment"] = dict(
                base_name=amend["base_name"],
                base_plan=amend["base_plan"],
                base_seal=amend["base_seal"],
                reason=amend["reason"],
                bridge_changes=amend["bridge_changes"],
                inherited_count=len(amend["inherited"]),
                supplemented_jobs=plan["jobs"],
            )
        persist(base / "diagnostics.json", measures)
        result["diagnostics"] = a.sha(base / "diagnostics.json")
    persist(base / "results.json", result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name")
    parser.add_argument("action", choices=["pack", "send", "review", "lock", "score"])
    parser.add_argument("--notice", action="store_true", help="Separate unscored Hippocampus pairs")
    parser.add_argument("--limit", type=int, default=1, help="Maximum new batches for send")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("Expected a positive limit")
    root = location(args.name)
    base = root / ("ablation" if args.notice else "assessment")
    plan = verify(root)
    batches = make_batches(root, plan, base, args.notice)
    total = sum(len(obj["requests"]) for _, obj in batches)
    print(len(batches), "batches", total, "requests")
    if args.action == "pack":
        return
    answers = collect(root, batches, args.action == "send", args.limit)
    print(len(answers), "sealed answers")
    if args.action == "send":
        return
    if len(answers) != total:
        raise RuntimeError("Incomplete answer receipts")
    items, rows = material(batches, answers)
    adjudication = ballot_stage(base, items, rows, args.action, plan["reviewers"])
    if adjudication:
        report(root, base, plan, rows, answers, adjudication, args.notice)


if __name__ == "__main__":
    main()
