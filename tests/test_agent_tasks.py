"""从交付给模型的输入独立复算 agent_v2 数据题，再交给生产判分器核对。"""

from collections import Counter, defaultdict, deque
import csv
from decimal import Decimal, ROUND_HALF_EVEN
from fractions import Fraction
import json
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import answers
import external_suite
import grade
import leakcheck
import prompting
import scorecard
import suites


def rows(ws, pattern):
    for path in sorted(ws.glob(pattern)):
        with path.open(encoding="utf-8-sig", newline="") as f:
            reader = csv.reader(f)
            next(reader)
            yield from reader


def freight(ws):
    charges, void, gross, used = Counter(), Counter(), Counter(), Counter()
    rates = [list(map(int, r)) for r in rows(ws, "contracts/*.csv")]
    orders = {}
    for key, a, rev, d, q, status, received in sorted(rows(ws, "shipments/*.csv"), key=lambda r: int(r[2])):
        if int(received) <= 90:
            orders[key] = (int(d), key, a, int(q), status)
    for d, _, a, q, status in sorted(orders.values()):
        if status == "VOID":
            void[a] += 1
            continue
        key = a, d // 30
        tariff = max(r for r in rates if r[0] <= d)
        for _ in range(q):
            used[key] += 1
            fee = tariff[1 if used[key] <= 400 else 2]
            charges[key] += fee
            gross[a] += fee
    exact = {a: Fraction(v * 12347, sum(gross.values())) for a, v in gross.items()}
    shares = {a: int(v) for a, v in exact.items()}
    for a in sorted(sorted(exact), key=lambda a: shares[a] - exact[a])[: 12347 - sum(shares.values())]:
        shares[a] += 1
    return dict(
        months=[[a, m, used[a, m], charges[a, m]] for a, m in sorted(used)],
        settlement=[[a, shares[a], gross[a] - shares[a]] for a in sorted(gross)],
        void=void,
    )


def stock(ws):
    units, sold, denied = defaultdict(deque), Counter(), []
    for n, (item, op, a, b, q, price) in sorted({int(n): r for n, *r in rows(ws, "journal/*.csv")}.items()):
        q = int(q)
        pile = units[item, a]
        if op == "IN":
            pile.extend([(n, int(price))] * q)
        elif q > len(pile):
            denied.append(n)
        elif op == "MOVE":
            units[item, b].extend(pile.popleft() for _ in range(q))
        else:
            sold[item] += sum(pile.popleft()[1] for _ in range(q))
    return dict(
        sold=sold,
        rejected=denied,
        closing=[[s, w, len(q), sum(v for _, v in q), q[0][0]] for (s, w), q in sorted(units.items()) if q],
    )


def sla(ws):
    shifts, holds = defaultdict(set), defaultdict(set)
    for store, pattern in [(shifts, "shifts.csv"), (holds, "holds/*.csv")]:
        for k, a, b in rows(ws, pattern):
            store[k].update(range(int(a), int(b)))
    times, violations, over = defaultdict(list), Counter(), {}
    for key, team, x, y, limit in rows(ws, "tickets.csv"):
        n = len(shifts[team].intersection(range(int(x), int(y))) - holds[key])
        times[team].append(n)
        if n > int(limit):
            over[key] = n - int(limit)
            violations[team] += 1
    return dict(
        teams=[
            [k, len(v), violations[k], sum(v), sorted(v)[-1 - len(v) // 20]] for k, v in sorted(times.items())
        ],
        worst=[[k, over[k]] for k in sorted(sorted(over), key=over.get, reverse=True)[:12]],
        zero=sum(v.count(0) for v in times.values()),
    )


def election(ws):
    votes, active, history, rounds = {}, list("ABCDEFGH"), defaultdict(list), []
    for key, *r in rows(ws, "polls/*.csv"):
        votes[key] = max(votes.get(key, []), r)
    ballots = [(rank, int(w)) for _, rank, w, c in votes.values() if c == "0"]
    while active:
        tally = Counter()
        for rank, w in ballots:
            tally[next((k for k in rank if k in active), None)] += w
        exhausted = tally.pop(None, 0)
        for k in active:
            history[k].insert(0, tally[k])
        drop = min(reversed(active), key=history.get)
        winner = max(active, key=tally.get)
        if tally[winner] * 2 > sum(tally.values()) or len(active) == 1:
            drop = None
        rounds.append([{k: tally[k] for k in active}, exhausted, drop])
        if not drop:
            break
        active.remove(drop)
    return dict(winner=winner, withdrawn=len(votes) - len(ballots), rounds=rounds)


def lineage(ws):
    from functools import lru_cache

    nodes = defaultdict(dict)
    for trace, node, ver, deps, ms, status in rows(ws, "regions/*.csv"):
        nodes[trace][node] = max(nodes[trace].get(node, ()), (int(ver), deps, int(ms), status))

    @lru_cache(None)
    def walk(trace, node):
        _, deps, ms, status = nodes[trace][node]
        if status != "ok":
            raise ValueError
        if not deps:
            return -ms, [node]
        elapsed, route = min(walk(trace, d) for d in deps.split("|"))
        return elapsed - ms, route + [node]

    success, blocked, hits = [], [], Counter()
    for trace in sorted(nodes):
        try:
            ms, path = walk(trace, "N31")
        except ValueError:
            blocked.append(trace)
        else:
            hits.update(path[:-1])
            success.append((ms, trace, path))
    return dict(
        hits=hits,
        blocked=blocked,
        total_ms=-sum(x[0] for x in success),
        slow=[[k, -ms, p] for ms, k, p in sorted(success)[:8]],
    )


def restore(ws):
    snap = json.loads((ws / "state/base.json").read_bytes())
    balance = snap["balances"]
    stack, undo, bad = [], [], []
    for seq, (op, x, y, n) in sorted({int(s): r for s, *r in rows(ws, "segments/*.csv")}.items()):
        if seq <= snap["through"]:
            continue
        if op == "open":
            stack.append(len(undo))
        elif op in ("abort", "close"):
            if not stack:
                bad.append(seq)
                continue
            cursor = stack.pop()
            if op == "abort":
                while len(undo) > cursor:
                    k, v = undo.pop()
                    balance[k] = v
        elif op != "add" and balance[x] < int(n):
            bad.append(seq)
        else:
            undo.append((x, balance[x]))
            balance[x] += int(n) if op == "add" else -int(n)
            if op == "move":
                undo.append((y, balance[y]))
                balance[y] += int(n)
    if stack:
        for k, v in reversed(undo[stack[0] :]):
            balance[k] = v
    return dict(balance=balance, count=len(bad), last=bad[-20:], open=len(stack))


def policy(ws):
    rules = sorted(
        rows(ws, "bulletins/*.csv"), key=lambda r: (-int(r[7]), r[1] == "*", r[2] == "*", -int(r[5]), r[0])
    )
    out = {}
    for key, s, p, d, view in rows(ws, "requests.csv"):
        out[key] = ["review", None]
        for uid, site, prod, a, b, publication, state, _, action in rules:
            if (
                state == "live"
                and int(publication) <= int(view)
                and site in ("*", s)
                and prod in ("*", p)
                and int(a) <= int(d) < int(b)
            ):
                out[key] = [action, uid]
                break
    return dict(decisions=out, counts=Counter(x[0] for x in out.values()))


def lab(ws):
    specs = {k: list(map(int, r)) for k, *r in rows(ws, "instruments.csv")}
    invalid, by_batch, checks = Counter(), defaultdict(list), {}
    for batch, _, sensor, day, x, unit, flag in rows(ws, "samples/*.csv"):
        group = by_batch[batch]
        a, b, bias, factor = specs[sensor]
        if flag != "ok":
            invalid["flag"] += 1
        elif not a <= int(day) <= b:
            invalid["date"] += 1
        else:
            group.append((Decimal(x) * (1000 if unit == "mV" else 1) - bias) * factor / 1000)
    for key, values in by_batch.items():
        if len(values) < 4:
            checks[key] = [len(values), None, "repeat"]
        else:
            avg = (sum(values) - max(values) - min(values)) / (len(values) - 2)
            checks[key] = [
                len(values),
                int(avg.to_integral_value(rounding=ROUND_HALF_EVEN)),
                "pass" if 3500 <= avg <= 6500 else "check",
            ]
    return dict(checks=checks, retest=sorted(k for k, v in checks.items() if v[1] is None), invalid=invalid)


def test_agent_suite_and_scorecard():
    hard = suites.load_suite("agent-hard")
    pilot = suites.load_suite("agent-pilot")
    assert len(pilot["task_set"]) == 8 and pilot["task_set"] < hard["task_set"]
    assert len(hard["task_set"] & suites.load_suite("v1-core")["task_set"]) == 10
    assert suites.load_suite("plugin-stress")["task_set"] <= hard["task_set"]
    meta = [external_suite.load_task_dir(ROOT / "tasks" / tid) for tid in hard["task_ids"]]
    assert len(meta) == len({suites.cluster_of(t["task_id"], t) for t in meta}) == 32
    assert Counter(t["dimension"] for t in meta) == {"编程": 12, "日常办公": 12, "知识": 2, "长任务注意力": 6}
    assert sum(t["batch"] == "agent_v2" for t in meta if "batch" in t) == 12
    for t in meta:
        assert scorecard.axis_of(t["task_id"])
        assert "仅限" not in t["license"]
        assert not leakcheck.HARD_RX.search(prompting.render(t))
        if t.get("batch") == "agent_v2":
            assert leakcheck.HARD_RX.search(t["task_id"])
            assert t["role"] == "suite"


@pytest.mark.parametrize("solve", [freight, stock, sla, election, lineage, restore, policy, lab])
def test_data_against_independent_replay(tmp_path, solve):
    (td,) = (ROOT / "tasks").glob("*-" + solve.__name__ + "-1214")
    result = solve(td / "workspace")
    target = tmp_path / "result.json"
    target.write_text(json.dumps(result), encoding="utf-8")
    assert grade.grade(str(td), str(tmp_path))["pass"]
    result.pop(next(iter(result)))
    target.write_text(json.dumps(result), encoding="utf-8")
    wrong = grade.grade(str(td), str(tmp_path))
    assert not wrong["pass"] and wrong["detail"]["missing"]


def test_data_variants_reproducible_and_clustered(tmp_path):
    def generate(name, seed):
        dest = tmp_path / name
        subprocess.run(
            [sys.executable, str(ROOT / "tools/gen_agent_data.py"), "--out", str(dest), "--seed", str(seed)],
            check=True,
        )
        assert not list(dest.glob("*/hidden"))
        ids = json.loads((dest / "suite.json").read_bytes())["task_ids"]
        return {external_suite.load_task_dir(dest / i)["cluster"]: dest / i for i in ids}

    fixed = generate("fixed", 1214)
    private = generate("private", 52)
    assert len(fixed) == 8 and fixed.keys() == private.keys()
    for k, td in fixed.items():

        def fp(path):
            return external_suite.task_fingerprint(external_suite.load_task_dir(path))

        assert fp(td) == fp(ROOT / "tasks" / td.name)
        assert answers.hidden_from_pack(str(td.parent), td.name) != answers.hidden_from_pack(
            str(tmp_path / "private"), private[k].name
        )
