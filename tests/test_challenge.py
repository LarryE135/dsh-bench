"""Recompute v3 deliveries from public files without using generator functions as oracles."""

import csv
import json
import subprocess
import sys
from collections import Counter, defaultdict, deque
from decimal import Decimal
from itertools import combinations
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(ROOT / "tools"))
import answers
import external_suite
import grade
import leakcheck
import prompting
import scorecard

import suites


def rows(ws, pattern):
    for file in sorted(ws.glob(pattern)):
        with file.open(encoding="utf-8-sig", newline="") as f:
            it = csv.reader(f)
            next(it)
            yield from it


def latest(ws, pattern, key, rev, issued, day):
    best = {}
    for row in rows(ws, pattern):
        k = tuple(row[i] for i in key)
        if int(row[issued]) <= day and (
            k not in best or int(row[rev]) > int(best[k][rev])
        ):
            best[k] = row
    return best.values()


def test_challenge_rosters():
    pilot, full, mix = (
        suites.load_suite(n)["task_set"]
        for n in ("agent-v3-pilot", "agent-v3", "agent-challenge")
    )
    assert pilot < full < mix and (len(pilot), len(full), len(mix)) == (8, 18, 32)
    assert full.isdisjoint(suites.load_suite("agent-hard")["task_set"])
    tasks = {t: external_suite.load_task_dir(TASKS / t) for t in mix}
    assert len({suites.cluster_of(t, x) for t, x in tasks.items()}) == 32
    assert Counter(tasks[t]["dimension"] for t in pilot) == dict.fromkeys(
        ["编程", "日常办公", "知识", "长任务注意力"], 2
    )
    assert Counter(t["batch"] for t in tasks.values()) == {
        "agent_v2": 9,
        "agent_v3": 18,
        "plugin_v1": 5,
    }
    assert all(t["role"] == "suite" and "CC0" in t["license"] for t in tasks.values())
    for tid in full:
        t = tasks[tid]
        assert t["batch"] == "agent_v3" and scorecard.axis_of(tid)
        assert leakcheck.HARD_RX.search(tid) and not leakcheck.HARD_RX.search(
            prompting.render(t)
        )
        assert t["timeout_s"] == 1800
    for new, old in [
        ("long-evidence-parcels", "pipe-batch-stock"),
        ("know-case-charter", "know-case-policy"),
        ("know-case-instrument", "know-case-lab"),
    ]:
        assert (
            tasks[new + "-2601"]["cluster"]
            == external_suite.load_task_dir(TASKS / (old + "-1214"))["cluster"]
        )


def test_index_preserves_existing_hashes(tmp_path, monkeypatch):
    import bench

    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(tmp_path / "tasks"))
    (tmp_path / "manifest").mkdir()
    for name in ("a", "b"):
        w = tmp_path / "tasks" / name / "workspace"
        w.mkdir(parents=True)
        (w / "in.csv").write_text(name, encoding="utf-8")
    bench._index_new_workspaces([{"task_id": "a"}])
    (tmp_path / "tasks/a/workspace/in.csv").write_bytes(b"changed")
    bench._index_new_workspaces([{"task_id": "b"}, {"task_id": "a"}])
    assert json.loads((tmp_path / "manifest/workspace_files.json").read_bytes()) == {
        "a": {"in.csv": "ca978112ca1bbdca"},
        "b": {"in.csv": "3e23e8160039594a"},
    }


def test_index_rejects_partial_scans(tmp_path, monkeypatch):
    import bench

    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(tmp_path / "tasks"))
    (tmp_path / "manifest").mkdir()
    path = tmp_path / "manifest/workspace_files.json"
    path.write_bytes(b"{}")
    ws = tmp_path / "tasks/a/workspace"
    ws.mkdir(parents=True)
    (ws / "data.csv").write_bytes(b"abc")
    monkeypatch.setattr(leakcheck, "SAFE_SCAN_MAX_BYTES", 2)
    with pytest.raises(ValueError, match="limit_bytes"):
        bench._index_new_workspaces([{"task_id": "a"}])
    assert path.read_bytes() == b"{}"


@pytest.mark.parametrize("name", ["rebates", "roster"])
def test_workbook_reconstruction(tmp_path, name):
    import shutil

    import audit_office_exec

    td = TASKS / f"office-self-{name}-2601"
    prompt = prompting.render(external_suite.load_task_dir(td))
    assert "output.xlsx" in prompt and "真实用户的原话" not in prompt
    shutil.copytree(td / "workspace", tmp_path, dirs_exist_ok=True)
    getattr(audit_office_exec, "s_" + name)(tmp_path)
    p = tmp_path / "output.xlsx"
    wb = openpyxl.load_workbook(p)
    assert all(tab.title in prompt for tab in wb)
    assert grade.grade(str(td), str(tmp_path))["pass"]
    bottom = wb.active.cell(wb.active.max_row, 2)
    assert bottom.value == 0
    bottom.value = None
    wb.save(p)
    g = grade.grade(str(td), str(tmp_path))
    assert not g["pass"] and len(g["detail"]["mismatches"]) == 1


def instrument(ws):
    book = [[k, s, *map(int, p)] for k, s, *p in rows(ws, "notices/*.csv")]
    counts = Counter()
    reject = Counter()
    batches = {r[0]: [] for r in rows(ws, "observations/*.csv")}
    for batch, _, _, t, s, d, flag, u, n in latest(
        ws, "observations/*.csv", [0, 1], 2, 3, 100
    ):
        if flag != "ok":
            reject["bad"] += 1
            continue
        for ident, meter, a, b, pub, _, offset, gain in sorted(
            book, key=lambda v: (-v[5], -v[4], v[0])
        ):
            if s == meter and a <= int(d) < b and pub <= int(t):
                counts[ident] += 1
                batches[batch].append(
                    (int(n) * (1000 if u == "mm" else 1) - offset) * gain
                )
                break
        else:
            reject["missing"] += 1
    out = {}
    for k, v in batches.items():
        if len(v) < 4:
            out[k] = [len(v), None, "repeat"]
            continue
        avg = Decimal(sum(v) - min(v) - max(v)) / (1000 * (len(v) - 2))
        out[k] = [len(v), round(avg), "pass" if 3500 <= avg <= 6500 else "check"]
    assert out["000"] == [0, None, "repeat"]
    assert out["085"] == [4, 3500, "check"] and out["086"] == [4, 3500, "pass"]
    return {"checks": out, "evidence": dict(counts), "invalid": dict(reject)}


def charter(ws):
    rules = list(rows(ws, "register/*.csv"))
    edits = sorted(rows(ws, "amendments/*.csv"), key=lambda x: (int(x[2]), int(x[0])))
    decisions = {}
    changed = []
    for case, loc, kind, d, t in rows(ws, "requests.csv"):
        revised = int(d) >= 25 and int(t) >= 40
        pause = {
            r: op == "pause"
            for _, r, p, x, op in edits
            if int(x) <= int(d) and int(p) <= int(t)
        }
        matches = []
        for key, area, what, start, end, pub, tier, act in rules:
            if (
                area not in ["*", loc[0], loc]
                or what not in ("*", kind)
                or int(t) < int(pub)
            ):
                continue
            if not int(start) <= int(d) or int(d) >= int(end) + int(not revised):
                continue
            rank = [-int(tier), -len(area.strip("*"))]
            if not revised:
                rank.reverse()
            matches.append((rank, what != kind, -int(pub), key, act))
        before = min(matches)[3] if matches else None
        hits = [row for row in matches if not pause.get(row[3], False)]
        after, act = min(hits)[3:] if hits else (None, "defer")
        decisions[case] = [before, after, act]
        if before != after:
            changed.append(case)
    return {"decisions": decisions, "changed": sorted(changed)}


def grammar(ws):
    lex = list(rows(ws, "lexicon.csv"))
    rules = list(rows(ws, "rules/*.csv"))

    def solve(text):
        # Bottom-up CYK, storing counts independently of the chosen witness.
        dp = {}

        def add(k, value, count, path):
            if k not in dp or value < dp[k][0]:
                dp[k] = [value, count, path]
            elif value == dp[k][0]:
                dp[k][1] += count
                dp[k][2] = min(path, dp[k][2])

        for i, ch in enumerate(text):
            for tag, state, t, w in lex:
                if ch == t:
                    add((i, i + 1, state), int(w), 1, [tag])
        for end in range(2, len(text) + 1):
            for start in reversed(range(end - 1)):
                for cut in range(start + 1, end):
                    for ident, node, a, b, cost in rules:
                        l = dp.get((start, cut, a))
                        r = dp.get((cut, end, b))
                        if l and r:
                            add(
                                (start, end, node),
                                l[0] + r[0] + int(cost),
                                l[1] * r[1],
                                [ident] + l[2] + r[2],
                            )
        return dp.get((0, len(text), "S"), [None, 0, []])

    return {"proofs": {i: solve(t) for i, t in rows(ws, "corpus.csv")}}


def catalog(ws):
    snapshots = []
    for day in (29, 61, 95):
        vals = latest(ws, "reports/*.csv", [0], 1, 2, day)
        links = {}
        conflicts = []
        for k, _, _, a, b, n, _, s in sorted(
            vals, key=lambda v: (-int(v[6]), int(v[2]), v[0])
        ):
            if s == "void":
                continue
            for t in [a, b]:
                links.setdefault((t, t), (0, []))
            if (a, b) in links:
                if links[a, b][0] != int(n):
                    conflicts.append(k)
                continue
            # Materialize all paths between the two components at the instant they join.
            add = {}
            for u, z in links:
                if z != a:
                    continue
                for x, v in links:
                    if x != b:
                        continue
                    for l, r, i, j, tag, d in [
                        (u, v, a, b, "+" + k, int(n)),
                        (v, u, b, a, "-" + k, -int(n)),
                    ]:
                        p, left = links[l, i]
                        q, right = links[j, r]
                        add[l, r] = (p + q + d, left + [tag] + right)
            links.update(add)
        snapshots.append(
            {
                "conflicts": conflicts,
                "checks": {
                    k: list(links.get((a, b), (None, [])))
                    for k, a, b in rows(ws, "checks.csv")
                },
            }
        )
    return {"snapshots": snapshots}


def parcels(ws):
    recall = {int(r[0]) for r in rows(ws, "recall.csv")}

    def calc(day):
        # Unit queue as a cross-check on the generator's split-lot arithmetic.
        q = defaultdict(deque)
        reject = []
        trace = []
        for seq, _, _, k, op, a, b, n, cancel in sorted(
            latest(ws, "records/*.csv", [0], 1, 2, day), key=lambda r: int(r[0])
        ):
            if int(cancel):
                continue
            units = q[k, a]
            seq, n = int(seq), int(n)
            if op == "in":
                units.extend([seq] * n)
            elif n > len(units):
                reject.append(seq)
            else:
                chunk = [units.popleft() for _ in range(n)]
                if op == "move":
                    q[k, b].extend(chunk)
                else:
                    trace.extend(
                        [seq, x, v]
                        for x, v in sorted(Counter(chunk).items())
                        if x in recall
                    )
        return {
            "rejected": reject,
            "closing": [
                [k, a, len(v), v[0], sum(x in recall for x in v)]
                for (k, a), v in sorted(q.items())
                if v
            ],
            "trace": trace,
        }

    return {"early": calc(60), "late": calc(100)}


def branches(ws):
    base = {k: int(v) for k, v in rows(ws, "base.csv")}
    # Presence of an ancestor is a set bit at that version number.
    live = {0: (1, base)}
    failed = []
    blocked = []
    fixes = []
    for row in sorted(
        set(map(tuple, rows(ws, "parts/*.csv"))), key=lambda r: int(r[0])
    ):
        i, op, a, b, k, v = row
        i, a, b = int(i), int(a), int(b)
        if a not in live or b not in live:
            blocked.append(i)
            continue
        left, x = live[a]
        right, y = live[b]
        cur = dict(x)
        if op == "put":
            cur[k] = int(v)
        else:
            ancestor = (left & right).bit_length() - 1
            _, old = live[ancestor]
            conflicts = sorted(c for c in base if len({old[c], x[c], y[c]}) == 3)
            if len(conflicts) > 1:
                failed.append([i, ancestor, conflicts])
                continue
            cur.update({c: y[c] for c in base if x[c] == old[c]})
            if conflicts:
                c = conflicts[0]
                if abs(y[c] - old[c]) < abs(x[c] - old[c]):
                    cur[c] = y[c]
                fixes.append([i, ancestor, c, cur[c]])
        live[i] = (left | right | 1 << i, cur)
    heads = [
        [k, live.get(k, (None, None))[1]]
        for k in sorted(int(r[0]) for r in rows(ws, "heads.csv"))
    ]
    return {"failed": failed, "blocked": blocked, "fixes": fixes, "heads": heads}


def transit(ws):
    waits = {s: int(t) for s, t in rows(ws, "transfers.csv")}
    # Work backwards from the destination. Each suffix is optimal given its first leg.
    feed = list(rows(ws, "feeds/*.csv"))
    trips = {}
    for q, a, b, t, cut in rows(ws, "requests.csv"):
        seen = set()
        valid = []
        for row in sorted(feed, key=lambda r: -int(r[1])):
            if int(row[2]) > int(cut) or row[0] in seen:
                continue
            seen.add(row[0])
            if row[-1] == "0" and int(row[6]) >= int(t):
                valid.append(row)
        paths = defaultdict(list)
        for ident, _, _, x, y, line, depart, arrive, fare, _ in sorted(
            valid, key=lambda v: -int(v[6])
        ):
            when, amount = int(arrive), int(fare)
            if y == b:
                best = [when, amount, 0, [ident]]
            else:
                best = min(
                    (
                        [
                            end,
                            price + amount - (discount if other == line else 0),
                            n + int(other != line),
                            [ident] + path,
                        ]
                        for start, other, discount, (end, price, n, path) in paths[y]
                        if start >= when + (waits[y] if other != line else 0)
                    ),
                    default=None,
                )
            if best:
                paths[x].append((int(depart), line, min(amount, 3), best))
        trips[q] = min((r for _, _, _, r in paths[a]), default=None)
    return {"journeys": trips}


def repair(ws):
    cost = defaultdict(dict)
    gates = defaultdict(list)
    live = defaultdict(set)
    for site, k, _, _, v in latest(ws, "status/*.csv", [0, 1], 2, 3, 90):
        if int(v):
            live[site].add(k)
    for site, k, v, g in rows(ws, "cost.csv"):
        cost[site][k] = (int(v), g)
    for s, k, n, lst in sorted(rows(ws, "network/*.csv")):
        gates[s].append((k, int(n), lst.split("|")))
    result = {}
    for s, needs in rows(ws, "schedule.csv"):
        # Every bit position represents one complete repair set. Evaluate all sets at once.
        options = sorted(cost[s].keys() - live[s])
        size = 1 << len(options)
        all_bits = (1 << size) - 1
        masks = {k: all_bits for k in live[s]}
        ok = all_bits
        locks = Counter()
        for i, k in enumerate(options):
            mask = all_bits // ((1 << (1 << i)) + 1) << (1 << i)
            masks[k] = mask
            group = cost[s][k][1]
            if group != "-":
                ok &= ~(locks[group] & mask)
                locks[group] |= mask
        for k, n, inputs in gates[s]:
            tmp = 0
            for subset in combinations(inputs, n):
                shared = all_bits
                for v in subset:
                    shared &= masks[v]
                tmp |= shared
            masks[k] = tmp
        for key in needs.split("|"):
            ok &= masks[key]
        best = None
        count = 0
        while ok:
            ix = (ok & -ok).bit_length() - 1
            ok &= ok - 1
            keys = [k for i, k in enumerate(options) if ix >> i & 1]
            rank = (sum(cost[s][k][0] for k in keys), len(keys))
            if best is None or best > rank:
                best, chosen, must, count = rank, keys, set(keys), 1
            elif best == rank:
                chosen = min(chosen, keys)
                must.intersection_update(keys)
                count += 1
        result[s] = [best[0], chosen, count, sorted(must)] if best else None
    return {"plans": result}


def clearing(ws):
    amounts = defaultdict(dict)
    for doc, r, c, x, w in rows(ws, "items/*.csv"):
        amounts[doc][int(r), int(c)] = int(x), int(w)
    quotas = defaultdict(dict)
    for doc, i, r, c in rows(ws, "quotas.csv"):
        quotas[doc][int(i)] = int(r), int(c)
    allocation, audit = {}, {}
    idx = range(6)
    for name, items in amounts.items():
        floors = {k: x // 100 for k, (x, _) in items.items()}
        need = tuple(quotas[name][r][0] - sum(floors[r, c] for c in idx) for r in idx)
        columns = []
        for c in idx:
            extra = quotas[name][c][1] - sum(floors[r, c] for r in idx)
            flexible = [r for r in idx if items[r, c][0] % 100]
            choices = []
            for up in combinations(flexible, extra):
                inc = [int(r in up) for r in idx]
                err = [abs(100 * inc[r] - items[r, c][0] % 100) for r in idx]
                cost = sum(err[r] * items[r, c][1] for r in idx)
                # The most significant bit is the earliest decision in row-major order.
                choices.append(
                    (inc, max(err), cost, sum(1 << (35 - 6 * r - c) for r in up))
                )
            columns.append(choices)

        # Two passes over columns. First minimize the peak, then cost under the fixed peak.
        def solve(bound=None, *, columns=columns, need=need):
            dp = {(0,) * 6: 0 if bound is None else (0, 0)}
            for c, choices in enumerate(columns):
                next_dp = {}
                for inc, err, weight, bits in choices:
                    if bound is not None and err > bound:
                        continue
                    for state, score in dp.items():
                        used = tuple(a + b for a, b in zip(state, inc))
                        if any(
                            not v <= total <= v + 5 - c for v, total in zip(used, need)
                        ):
                            continue
                        new = (
                            max(score, err)
                            if bound is None
                            else (score[0] + weight, score[1] | bits)
                        )
                        if used not in next_dp or new < next_dp[used]:
                            next_dp[used] = new
                dp = next_dp
            return dp[need]

        peak = solve()
        amount, mask = solve(peak)
        audit[name] = [peak, amount]
        allocation[name] = [
            [floors[r, c] + ((mask >> (35 - 6 * r - c)) & 1) for c in idx] for r in idx
        ]
    return {"audit": audit, "allocation": allocation}


def bundles(ws):
    offers = defaultdict(dict)
    rates = {}
    for lot, bid, vendor, cents, group, items in rows(ws, "offers/*.csv"):
        offers[lot][bid] = (
            vendor,
            int(cents),
            group,
            frozenset(map(int, items.split("|"))),
        )
    for lot, vendor, fee, threshold, credit in rows(ws, "rates.csv"):
        rates[lot, vendor] = int(fee), int(threshold), int(credit)
    awards, charges = {}, {}
    for lot, bids in offers.items():

        def covers(remaining, groups, *, bids=bids):
            if not remaining:
                yield []
                return
            last = max(remaining)
            for bid, (_, _, group, items) in bids.items():
                if last not in items or not items <= remaining or group in groups:
                    continue
                for rest in covers(
                    remaining - items, groups | ({group} if group != "-" else set())
                ):
                    yield rest + [bid]

        def evaluate(selection, *, bids=bids, lot=lot):
            gross = Counter()
            for bid in selection:
                v, cents, _, _ = bids[bid]
                gross[v] += cents
            due = {}
            for v, x in gross.items():
                fee, threshold, credit = rates[lot, v]
                due[v] = x + fee - (credit if x >= threshold else 0)
            return sum(due.values()), len(due), sorted(selection), due

        cost, _, picks, due = min(map(evaluate, covers(set(range(13)), set())))
        awards[lot], charges[lot] = picks, [cost, due]
    return {"awards": awards, "charges": charges}


@pytest.mark.parametrize(
    "solve",
    [
        clearing,
        bundles,
        instrument,
        charter,
        grammar,
        catalog,
        parcels,
        branches,
        transit,
        repair,
    ],
)
def test_strict_outputs(tmp_path, solve):
    (td,) = TASKS.glob("*-" + solve.__name__ + "-2601")
    result = solve(td / "workspace")
    path = tmp_path / "result.json"
    path.write_text(json.dumps(result), encoding="utf-8")
    g = grade.grade(str(td), str(tmp_path))
    assert g["pass"], g
    if solve is instrument:
        del result["checks"]["000"]
    elif solve is parcels:
        rejected = result["early"]["rejected"]
        rejected[0] = str(rejected[0])
    else:
        del result[next(iter(result))]
    path.write_text(json.dumps(result), encoding="utf-8")
    g = grade.grade(str(td), str(tmp_path))
    assert not g["pass"] and not g.get("grader_error"), g


def test_challenge_rotation(tmp_path):
    from io import BytesIO

    def generate(seed):
        dest = tmp_path / str(seed)
        subprocess.run(
            [
                sys.executable,
                "-B",
                str(ROOT / "tools/gen_challenge_data.py"),
                "--seed",
                str(seed),
                "--out",
                str(dest),
            ],
            check=True,
        )
        assert not list(dest.glob("*/hidden"))
        ids = json.loads((dest / "suite.json").read_bytes())["task_ids"]
        assert len(ids) == 12
        return {
            external_suite.load_task_dir(dest / i)["cluster"]: dest / i for i in ids
        }

    def normalize(files):
        # Container metadata may vary between openpyxl versions and operating systems.
        result = {}
        for name, data in files.items():
            if name.endswith(".xlsx"):
                wb = openpyxl.load_workbook(BytesIO(data))
                data = {s.title: list(s.values) for s in wb}
            result[name] = data
        return result

    def hidden(td):
        return normalize(answers.hidden_from_pack(str(td.parent), td.name))

    def public(td):
        return normalize(
            {
                p.relative_to(td).as_posix(): p.read_bytes()
                for p in td.rglob("*")
                if p.is_file()
            }
        )

    pinned, rotated = generate(2601), generate(7328)
    assert len(pinned) == 12 and pinned.keys() == rotated.keys()
    for cluster, td in pinned.items():
        shipped = TASKS / td.name
        assert public(td) == public(shipped)
        assert hidden(shipped) == hidden(td) != hidden(rotated[cluster])
