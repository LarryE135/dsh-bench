"""Read-only P0 regression and pre-registered, unscored notice experiment."""
from collections import Counter, defaultdict
from copy import deepcopy

from .capture import reconstruct
from .diagnostics import diagnostics, memory_text
from .lab import LAB, archive as a
from .panel import review_item, scores
from .preflight import bank
from .retest import digest, review_key

P0 = LAB / "runs/retest-20261219"
BASELINE = {
    "final-checksums.json": "3680007693b710f1cf9fcfdcf54354604f3569af7842c8f5e002191d8a68d45a",
    "result/final-checksums.json": "1c33f920d9e8097b820e65e6b480c9338ad186b59ec7d8eadbb01b95cc07c57c",
}
NOTICE = "（**只是字面上最接近的一段，不是确认。** 对不上就当没想起来——别拿它当发生过的事去接话。出处写着它是哪场对话说的，但那不代表你说的这句话就是这个意思。）"


def recovered_sources():
    """Reverse the two recorded P0 changes. Check against each original manifest, never execute."""
    current = (P0 / "p0_reader.py").read_bytes().decode("utf8")
    pinned = "sys.path.insert(0, str(ROOT))\nimport pinned_env  # noqa: F401"
    original = ('MEM_LAB = Path(r"F:\\code\\T3Code\\Work\\dsh-bench\\mem-lab")\n'
                "sys.path.insert(0, str(MEM_LAB))\nsys.path.insert(0, str(ROOT))")
    second = current.replace(pinned, original)
    # First manifest predates the Path -> str fix to the child process environment.
    first = second.replace('str(runtime("0.3.0-rc.2"))', 'runtime("0.3.0-rc.2")')
    versions = {"b001": first, "b002": second, "b003-b016": current}
    for i in range(1, 17):
        batch = f"b{i:03d}"
        expected = a.read(P0 / "reader" / batch / "cohorts/public/requests.json")["wrapper"]
        assert a.digest(versions.get(batch, current)) == expected, batch
    return {k: v.encode() for k, v in versions.items()}


def notice_experiment(rows):
    """Pair 12 regressions with 12 deterministically selected stable controls. No answer reuse."""
    groups = defaultdict(list)
    for short, wide, payload in rows:
        if not memory_text(payload).endswith(NOTICE) or not short:
            continue
        if wide["verdict"] == short["verdict"]:
            group = "stable"
        elif short["verdict"] == "P":
            group = "regressed"
        else:
            continue
        groups[group].append((wide, payload))
    assert len(groups["regressed"]) == 12 and len(groups["stable"]) >= 12
    result = []
    for group in ("regressed", "stable"):
        for row, payload in sorted(groups[group], key=lambda item: digest(item[0]["qid"]))[:12]:
            reduced = deepcopy(payload)
            user = reduced["messages"][1]
            assert user["content"].count(NOTICE) == 1
            user["content"] = user["content"].replace(NOTICE, "")
            assert memory_text(reduced) + NOTICE == memory_text(payload)
            result.append(dict(qid=row["qid"], job=row["job"], review_context=row["review_context"],
                               group=group, original=payload, without=reduced))
    assert len({r["qid"] for r in result}) == 24
    return result


def old_receipts():
    answers, payloads, wrappers = {}, {}, Counter()
    expected = {r["request"]: r for r in a.csvdata(P0 / "result/requests.csv")}
    for manifest in sorted(P0.glob("reader/b*/cohorts/public/requests.json")):
        folder = manifest.parents[2]
        batch = a.read(manifest)
        sealed = a.read(folder / "responses.json")
        assert sealed["manifest"] == a.sha(manifest)
        assert batch["requests"].keys() == sealed["answers"].keys()
        wrappers[batch["wrapper"]] += len(batch["requests"])
        for h, obj in batch["requests"].items():
            row = expected.pop(h)
            file = folder / "answers" / (h + ".json")
            assert a.sha(file) == row["file_sha"] == sealed["answers"][h]
            record = a.read(file)
            assert folder.name == row["batch"] and record["manifest"] == sealed["manifest"]
            assert digest(obj) == h == record["request_hash"] and h not in answers
            text = record["response"]["choices"][0]["message"]["content"]
            assert text.strip() and a.digest(text) == record["text_hash"] == row["text_hash"]
            answers[h], payloads[h] = text, obj
    assert not expected and len(answers) == 2950
    return answers, payloads, dict(wrappers)


def historical_scores(items, payloads, answers):
    """Exercise P1 grouping on ORIGINAL inputs and published verdicts, never on corrected requests."""
    votes = {r["key"]: r for r in a.csvdata(P0 / "result/votes.csv")}
    rows, verdicts, disputed = [], {}, set()
    passed = Counter()
    questions = {}
    for item in items:
        p, k, n = item["plugin"], item["job"], int(item["limit"])
        if k not in questions:
            s = bank(k)
            questions[k] = s, {q["qid"]: q for q in s["questions"]}
        suite, by_id = questions[k]
        q, h = by_id[item["qid"]], item["request"]
        v = votes[item["key"]]
        # P0 escaped formula-like text on CSV export. Bind the original receipt, never that prefix.
        answer = answers[h]
        exported = "'" + answer if answer.lstrip().startswith(("=", "+", "-", "@")) else answer
        assert v["text"] == exported and v["final"] == item["verdict"]
        assert (v["r1"], v["r2"]) == (item["r1"], item["r2"])
        key, _ = review_item(suite, q, item, payloads[h], answers[h])
        assert verdicts.setdefault(key, v["final"]) == v["final"]
        if v["r1"] != v["r2"]:
            disputed.add(key)
        rows.append(dict(plugin=p, job=k, limit=n, qid=q["qid"], key=key,
                         request=h, cluster=q.get("cluster_id")))
        passed[k[:2], p, n] += int(v["final"] == "P")
    xs = {(r["plugin"], r["budget"]): r for r in scores(rows, verdicts)}
    checked = Counter()
    for track, table in (("xs", "xs_rankings"), ("xa", "xa_comparison"), ("ob", "ob_rankings")):
        for r in a.csvdata(P0 / f"result/{table}.csv"):
            for n in (256, 1024):
                p = r["plugin"]
                assert passed.pop((track, p, n)) == int(r[f"{track}_{n}_pass"])
                if track == "xs":
                    rank = xs.pop((p, n))
                    assert rank["passed"] == int(r[f"xs_{n}_pass"]) and rank["rank"] == int(r[f"rank_{n}"])
                    assert format(rank["macro49"], ".2%") == r[f"xs_{n}_macro49"]
                checked[track] += 1
    assert not passed and not xs and checked == dict(xs=40, xa=6, ob=40)
    assert len(disputed) == 58 and len(verdicts) == 2962
    return dict(checked=dict(checked), disputed_inputs=len(disputed), new_votes=0,
                scope="P0 requests and historical verdicts only. No P1 scores.")


def regression():
    """Replay new gates on every selected trace. Never pair a changed prompt with an old answer."""
    verified = {}
    for name, expected in BASELINE.items():
        path = P0 / name
        assert a.sha(path) == expected
        table = a.read(path)
        entries = table.get("sha256", table)
        assert all(a.sha(path.parent / f) == h for f, h in entries.items())
        verified[name] = len(entries)
    items = {(r["plugin"], r["job"], r["qid"], int(r["limit"])): r
             for r in a.csvdata(P0 / "result/items.csv")}
    answers, payloads, wrappers = old_receipts()
    replay = historical_scores(items.values(), payloads, answers)
    fixes, hippo, residual = [], [], []
    split, bound, count = defaultdict(set), defaultdict(set), Counter()
    dispositions = defaultdict(Counter)
    restored = set()
    for job in a.csvdata(P0 / "result/jobs.csv"):
        p, k = job["plugin"], job["job"]
        folder = P0 / "runs" / p / job["record"]
        meta = a.read(folder / "done.json")
        assert a.sha(folder / "done.json") == job["done_sha"]
        assert all(a.sha(folder / f) == h for f, h in meta["files"].items())
        suite = bank(k)
        assert (meta["plugin"], meta["job"], meta["suite"]) == (p, k, digest(suite))
        projected = reconstruct(folder, suite, p, k, meta["namespace"], a.read(folder / "data.json"))
        cached = a.read(folder / "inputs.json")
        count["jobs"] += 1
        count["operations"] += sum(projected["receipts"].values())
        dispositions[p + "/" + k[:2]].update(projected["diagnostics"]["write_counts"])
        for r, old in zip(projected["slots"], cached["slots"], strict=True):
            qid, limit = r["qid"], r["limit"]
            item = items.pop((p, k, qid, limit))
            h, new = item["request"], r["request"]
            assert (qid, limit) == (old["qid"], old["limit"])
            assert r["reason"] == "answer" and r["review_context"] == item["review_context"]
            if old["reason"] == "unverified_verbatim":
                assert p == "lingshu" and k.startswith("ob") and item["d006"] == "1"
                restored.add(qid)
            else:
                assert old["request"] == h
            # Count how many historical verdicts would need independent evidence.
            assert digest([item["review_context"], answers[h]]) == item["key"]
            split[item["key"]].add(review_key(item, payloads[h], answers[h]))
            bound[review_key(item, payloads[h], answers[h])].add(h)
            count["slots"] += 1
            msg = projected["requests"][new]
            assert digest(msg) == new
            if h != new:
                before, after = memory_text(payloads[h]), memory_text(msg)
                assert limit == 256 and before.startswith(after)
                suffix = before[len(after):]
                assert suffix in ("→ call", "→", "<!")
                check = deepcopy(payloads[h])
                check["messages"][1]["content"] = check["messages"][1]["content"].replace(before, after, 1)
                assert check == msg
                fixes.append(dict(plugin=p, job=k, qid=qid, limit=limit, removed=suffix,
                                  previous=h, corrected=new))
            if limit == 256:
                short, previous = memory_text(msg), item
            else:
                assert previous["qid"] == qid and memory_text(msg).startswith(short)
                if p == "hippo" and k.startswith("xs") and NOTICE not in short:
                    hippo.append((previous, item, msg))
        if k == "xs06":
            assert projected["requests"] == cached["requests"]
            d = diagnostics(suite, p, k, a.jl(folder / "audit.jsonl"), projected, answers,
                            metadata_field=a.field)
            for target, status in d["lifecycle"].items():
                reads = {q: r for q, r in d["reads"].items() if "visible" in r["observation"]}
                assert len(reads) == 5
                hits = [q for q, r in reads.items() if r["observation"]["visible"][target]]
                residual.append(dict(plugin=p, target=target, direct=target in hits, hits=hits,
                                     status_without_neutral=status, evidence=reads[target]["observation"]["evidence"],
                                     layers={str(n): {layer: [q for q, r in reads.items() if r[str(n)][target][layer]]
                                             for layer in ("memory", "answer")} for n in (256, 1024)}))
    count.update(changed=len(fixes), restored=len(restored), ambiguous=sum(len(s) > 1 for s in split.values()),
                 old_keys=len(split), bound_keys=len(bound), direct=sum(r["direct"] for r in residual),
                 across=sum(bool(r["hits"]) for r in residual), targets=len(residual))
    assert not items and all(len(hashes) == 1 for hashes in bound.values())
    assert (count["jobs"], count["operations"], count["slots"]) == (396, 16113, 4990)
    assert (count["changed"], count["restored"], count["ambiguous"]) == (4, 40, 204)
    assert (count["direct"], count["across"], count["targets"]) == (49, 55, 80)
    assert len(recovered_sources()) == len(wrappers) == 3
    assert dispositions["memu/ob"]["skipped"] == 124 and dispositions["keeper/ob"]["skipped"] == 121
    return dict(files=verified, counts=dict(count), historical_wrappers=wrappers, replay=replay, corrections=fixes,
                writes=dict(dispositions), withdrawal=residual), notice_experiment(hippo)


if __name__ == "__main__":
    report, experiment = regression()
    print(report["counts"], len(experiment), "notice pairs, no dispatch")
