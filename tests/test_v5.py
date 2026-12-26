"""Offline cross-checks for the v5 panel. Regenerate, solve from inputs and test mutations."""

import csv
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from itertools import combinations, product
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tools")]
import answers
import audit_office_exec
import diagnose_v5
import external_suite
import gen_v5_data
import grade
import leakcheck
import prompting
import run_bench
import scorecard
from challenge.weave import align

import bench
import suites


def answer(tid):
    return json.loads(answers.hidden_from_pack(TASKS, tid)["expected.json"])["json"]


def test_diagnostic_counts_do_not_change_grades(tmp_path):
    tid = "know-case-rulings-5101"
    obj = answer(tid)
    obj["draft"]["F26"][1] = "-"
    saved = tmp_path / "delivery.json"
    saved.write_bytes(json.dumps(obj).encode())
    result = diagnose_v5.diagnose(TASKS / tid, tmp_path)["diagnostics_only"]
    assert result["初稿用途"] == {"correct": 127, "total": 128}
    assert result["放行变更"] == {"correct": 32, "total": 32}
    assert not grade.grade(str(TASKS / tid), str(tmp_path))["pass"]
    saved.write_bytes(b'{"draft":{},"draft":{}}')
    with pytest.raises(ValueError, match="duplicate"):
        diagnose_v5.diagnose(TASKS / tid, tmp_path)


def test_roster_and_pre_plan(tmp_path):
    ids = suites.load_suite("agent-v5")["task_ids"]
    tasks = [t for t in run_bench.load_tasks(str(TASKS), "all") if t["task_id"] in ids]
    assert len(ids) == len(tasks) == len({t["cluster"] for t in tasks}) == 8
    assert Counter(t["dimension"] for t in tasks) == dict.fromkeys(
        ("编程", "知识", "长任务注意力", "日常办公"), 2
    )
    for t in tasks:
        tid = t["task_id"]
        assert (
            t["role"] == "suite" and t["batch"] == "agent_v5" and "CC0" in t["license"]
        )
        assert t["timeout_s"] == 1800 and scorecard.axis_of(tid)
        assert leakcheck.HARD_RX.search(tid) and not leakcheck.check_task(
            str(TASKS / tid)
        )
        if tid.startswith("code-algo-"):
            assert scorecard.axis_of(tid) == "算法编程"
            assert "6 秒" in prompting.render(t)
        if "revision_prompt" in t:
            assert "更正函" not in prompting.render(
                t
            ) and "更正函" in prompting.revision(t)
    cfg = json.loads((ROOT / "config.example.json").read_bytes())
    cfg["_experiment"] = {"id": "test-plan-v5"}
    plan = [(cfg["base_arm"], [r]) for r in range(cfg["pre_repeats"])]
    assert len(bench.pending_grid(cfg, plan, tasks, str(TASKS), str(tmp_path))) == 16


def test_seed_and_input_reproduction(tmp_path):
    ids = gen_v5_data.generate(tmp_path, 5101)
    answers.pack(str(tmp_path))
    assert len(ids) == 4
    for tid in ids:

        def fingerprints(base, tid=tid):
            t = external_suite.load_task_dir(base / tid)
            return external_suite.task_fingerprint(t)

        if tid.startswith("office-"):
            # openpyxl may serialize differently across supported versions.
            for file in ("input.xlsx", "本期.xlsx"):

                def rows(base, name, tid=tid):
                    return [
                        list(ws.values)
                        for ws in openpyxl.load_workbook(
                            base / tid / "workspace" / name
                        )
                    ]

                assert rows(tmp_path, file) == rows(TASKS, file)
        else:
            assert fingerprints(tmp_path) == fingerprints(TASKS)


def naive_canopy(s):
    rows = iter(s.splitlines())
    n, q = map(int, next(rows).split())
    w = [0, *map(int, next(rows).split())]
    adj = [set() for _ in range(n + 1)]
    for _ in range(n - 1):
        u, v = map(int, next(rows).split())
        adj[u].add(v)
        adj[v].add(u)
    out = []
    for _ in range(q):
        op, *args = next(rows).split()
        u, v, *ab = map(int, args)
        if op == "X":
            a, b = ab
            adj[u].remove(v)
            adj[v].remove(u)
            adj[a].add(b)
            adj[b].add(a)
            continue
        parent = {u: None}
        todo = [u]
        for x in todo:
            for y in adj[x] - parent.keys():
                parent[y] = x
                todo.append(y)
        assert len(parent) == n
        p = []
        while v:
            p.insert(0, v)
            v = parent[v]
        if op == "A":
            for j, x in enumerate(p):
                w[x] += ab[0] + ab[1] * j
        else:
            pos = {x: i for i, x in enumerate(p)}
            # First vertex on the path encountered going back to u is the projection.
            for x in todo[1:]:
                if x not in pos:
                    pos[x] = pos[parent[x]]
            out.append([sum(w[i] * j**e for i, j in pos.items()) for e in range(3)])
    return out


def naive_echo(s):
    rows = iter(s.splitlines())
    n, m, q, k = map(int, next(rows).split())
    settings = [None] + [tuple(map(int, next(rows).split())) for _ in range(m)]
    stream = [0, *map(int, next(rows).split())]
    scores = {}
    for i in range(1, n + 1):
        hist = Counter()
        for j in range(i, n + 1):
            hist[stream[j]] += 1
            scores[i, j] = sum(
                w
                for t, (lo, hi, w) in enumerate(settings[1:], 1)
                if lo <= hist[t] <= hi
            ) - k * (j - i + 1)
    out = []
    for _ in range(q):
        l, h, d = map(int, next(rows).split())
        allowed = {p: x for p, x in scores.items() if l <= p[0] <= h and p[1] <= d}
        best = max(allowed.values())
        top = [p for p, x in allowed.items() if x == best]
        out.append([best, len(top), sum(j - i + 1 for i, j in top), *min(top)])
    return out


@pytest.mark.parametrize(
    "name,solver", [("canopy", naive_canopy), ("echo", naive_echo)]
)
def test_algorithm_oracles(name, solver):
    tid = f"code-algo-{name}-0"
    checks = json.loads(answers.hidden_from_pack(TASKS, tid)["tests.json"])
    assert checks[0]["input"] == (TASKS / tid / "workspace" / "example.in").read_text()
    assert (
        checks[0]["output"] == (TASKS / tid / "workspace" / "example.out").read_text()
    )
    small = [c for c in checks if int(c["input"].split(maxsplit=1)[0]) < 100]
    assert len(small) == 8 and len(checks) >= 10
    for c in small:
        assert solver(c["input"]) == [
            list(map(int, l.split())) for l in c["output"].splitlines()
        ]
    if name == "echo":
        # In the all-zero stress case every possible clip ties.
        it = iter(checks[8]["input"].splitlines())
        n, m, q, k = map(int, next(it).split())
        assert k == 0 and all(next(it).split()[-1] == "0" for _ in range(m))
        assert len(next(it).split()) == n
        values = checks[8]["output"].splitlines()
        assert len(values) == q
        for row, sol in zip(it, values):
            l, h, d = map(int, row.split())
            a, b = d - l + 1, d - h
            ways = (a * (a + 1) - b * (b + 1)) // 2
            length = (a * (a + 1) * (a + 2) - b * (b + 1) * (b + 2)) // 6
            assert list(map(int, sol.split())) == [0, ways, length, l, l]


def test_inquiry_by_final_train():
    tid = "long-evidence-inquiry-5101"
    ws = TASKS / tid / "workspace"
    stations = defaultdict(list)
    with (ws / "列车表.csv").open(encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            stations[row["站号"]].append(row["车名"])
    records = {}
    shapes = set()
    for f in (ws / "卷宗").glob("*.txt"):
        for line in f.read_text(encoding="utf8").splitlines():
            st, rid, ver, day, w, t = line.split("|")
            x, y = dict.fromkeys(re.findall("《(.*?)》", t))
            shape = t.replace(f"《{x}》", "甲").replace(f"《{y}》", "乙")
            shapes.add(shape)
            for cut in [30, 60]:
                if int(day) <= cut:
                    key = st, cut, rid
                    records[key] = max(
                        records.get(key, (0,)), (int(ver), x, y, shape, int(w))
                    )
    # Independent manual reading in Unicode order, after replacing the two train names.
    first = {
        0,
        2,
        5,
        6,
        10,
        12,
        16,
        21,
        22,
        25,
        27,
        28,
        31,
        34,
        38,
        40,
        43,
        44,
        45,
        46,
        47,
        48,
        57,
        58,
        59,
        63,
        65,
        68,
        72,
        75,
    }
    unsure = {13, 14, 15, 20, 24, 32, 33, 36, 37, 41, 42, 51, 56, 66, 67, 69}
    assert (
        len(shapes) == 76 and sorted(shapes)[40] == "甲和乙若按到站时间倒排，先写乙。"
    )
    idx = {s: n for n, s in enumerate(sorted(shapes))}
    claims = defaultdict(list)
    for (st, cut, rid), (_, x, y, t, w) in records.items():
        if idx[t] in unsure:
            continue
        if idx[t] not in first:
            x, y = y, x
        claims[st, cut].append((rid, x, y, w))
    expected = answer(tid)
    for (st, cut), edges in claims.items():
        weights = Counter()
        for _, x, y, w in edges:
            weights[x, y] += w
        names = stations[st]
        dp = {(): (0, 1, ())}
        for size in range(1, len(names) + 1):
            for members in combinations(names, size):
                costs = []
                for last in members:
                    others = tuple(t for t in members if t != last)
                    prev, n, path = dp[others]
                    costs.append(
                        (
                            prev + sum(weights[last, t] for t in others),
                            n,
                            path + (last,),
                        )
                    )
                best = min(costs)[0]
                dp[members] = (
                    best,
                    sum(n for c, n, _ in costs if c == best),
                    min(p for c, _, p in costs if c == best),
                )
        loss, count, path = dp[tuple(names)]
        broken = sorted(rid for rid, x, y, _ in edges if path.index(x) > path.index(y))
        assert [loss, count, list(path), broken] == expected[st][cut // 30 - 1]


def test_pooled_workbook_and_damage(tmp_path):
    tid = "office-self-pooling-5101"
    td = TASKS / tid
    run = tmp_path / "work"
    shutil.copytree(td / "workspace", run)
    audit_office_exec.s_pooling(run)
    score = grade.grade(str(td), str(run))
    assert score["pass"] and score["detail"]["changed_cells"] == 1428
    p = run / "output.xlsx"
    wb = openpyxl.load_workbook(p)
    assert wb["方案"]["G2"].value == 16
    wb["方案"]["G2"] = 1
    wb.save(p)
    assert not grade.grade(str(td), str(run))["pass"]


def test_grants_transposed_by_purpose():
    # Independent reading by channel (H T W A), using each author's own title numbers.
    tid = "know-case-rulings-5101"
    catalog = TASKS / tid / "workspace" / "目录.csv"
    grants = """134 234 34 1234
34 1234 23 14
23 14 23 1234
12 134 2 124
134 24 23 14
234 23 34 14
124 34 14 1234
1234 123 2 1
34 12 13 124
234 234 13 14
23 1 234 1234
124 123 234 134
12 234 24 13
234 123 123 24
23 13 124 13
124 23 14 123
134 23 134 124
34 124 234 4
234 123 234 123
23 124 12 34
134 123 234 124
134 3 14 234
23 14 123 124
34 13 124 12""".splitlines()
    changes = {
        "陶然": "134 34 4 124",
        "郝川": "14 13 4 14",
        "山眠": "124 134 - 1234",
        "潮声": "12 34 13 234",
        "薛礼": "134 234 123 124",
        "阮南": "234 34 12 34",
        "河狸": "23 123 23 4",
        "崔元": "2 4 1 3",
        "方椿": "134 13 124 2",
    }
    with catalog.open(encoding="utf-8-sig") as fh:
        letters = list(csv.reader(fh))[1:]

    def unpack(revision):
        allowed = defaultdict(set)
        for (role, who, *titles), rule in zip(letters, grants):
            if revision:
                rule = changes.get(who, rule)
            for code, slots in zip("HTWA", rule.split()):
                for i in slots.replace("-", ""):
                    allowed[titles[int(i) - 1], code].add(
                        {"画面": "P", "配乐": "M", "旁白": "N"}[role]
                    )
        return {
            t: [
                "".join(a for a in "PMN" if a not in allowed[t, c]) or "-"
                for c in "HTWA"
            ]
            for _, _, *titles in letters
            for t in titles
        }

    draft, rev = unpack(False), unpack(True)
    for tid_key, row in rev.items():
        row.append(
            "".join(
                c
                for c, x, y in zip("HTWA", draft[tid_key], row)
                if (x == "-") != (y == "-")
            )
            or "-"
        )
    assert {"draft": draft, "revision": rev} == answer(tid)


def test_private_messages_by_equivalence_classes():
    tid = "know-case-signals-5101"
    path = TASKS / tid / "workspace" / "场景表.csv"
    with path.open(encoding="utf-8-sig") as fh:
        raw = {key: r for key, *r in list(csv.reader(fh))[1:]}
    active = set(raw)
    log = {i: [(x,) for x in r[3:]] for i, r in raw.items()}
    official = answer(tid)

    def evaluate(active):
        cells = {}

        def know(who, truth, common=False):
            if (who, common) not in cells:
                if not common:
                    blocks = defaultdict(set)
                    for x in active:
                        blocks[tuple(log[x][j] for j in who)].add(x)
                    cells[who, common] = list(blocks.values())
                else:
                    # Merge equivalence classes rather than traversing an adjacency graph.
                    pool = [{x} for x in active]
                    for a in who:
                        know((a,), set())
                        for cell in cells[(a,), False]:
                            group = set().union(
                                *(block for block in pool if block & cell)
                            )
                            pool = [block for block in pool if not block & cell] + [
                                group
                            ]
                    cells[who, common] = pool
            return set().union(
                *(block for block in cells[who, common] if block <= truth)
            )

        def K(a, p):
            return know((a,), p)

        def P(a, p):
            return active - K(a, active - p)

        def T(a, p):
            return K(a, p) | K(a, active - p)

        def C(a, b, p):
            return know((a, b), p, True)

        def D(a, b, p):
            return know((a, b), p)

        a, b, c, d = range(4)
        red, blue, green = ({x for x in active if raw[x][i] == "1"} for i in range(3))
        r = [
            None,
            T(a, red),
            active - K(b, blue),
            active - T(c, green),
            P(d, red ^ blue),
            K(a, active - T(b, blue)),
            active - K(b, K(a, red)),
            P(c, K(a, active - green)),
            P(a, active - (K(d, red) | K(d, active - blue))),
            K(d, T(a, green) | T(b, green)),
            K(c, red | blue) - K(c, red) - K(c, blue),
            active - (K(b, active - red) - T(a, blue)),
            K(a, active - (green & T(d, red))),
            D(a, b, red) - K(a, red) - K(b, red),
            T(c, K(d, blue)),
            active - T(d, T(a, green)),
            C(a, b, active - (red - green)),
            (K(b, red) & K(c, red)) - C(b, c, red),
            C(b, c, P(a, blue)),
            D(c, d, K(a, red) | K(b, green)),
            T(a, C(c, d, active - blue)),
            P(b, T(c, red) - T(d, blue)),
            (active - (red ^ blue)) - C(a, d, active - (red ^ blue)),
            P(c, K(a, blue)) & P(c, K(a, active - blue)),
            K(b, T(a, red) ^ T(d, green)),
            K(a, active - T(b, K(c, red))),
            K(d, active - D(a, b, green)),
            D(a, c, active - K(b, T(d, blue))),
            C(a, b, T(c, K(d, active - red))),
            active - T(b, K(a, green) ^ K(c, blue)),
            C(a, d, D(b, c, active - (red & blue))),
        ]
        return r

    for step in range(4):
        r = evaluate(active)
        assert {x: [n for n in range(1, 31) if x in r[n]] for x in active} == official[
            f"T{step}"
        ]
        if step < 3:
            keep, private = [
                (2, [(1, 4), (8, 2), (3, 8), (7, 3)]),
                (6, [(13, 4), (14, 12), (9, 17), (5, 11)]),
                (22, [(29, 24), (21, 25), (16, 27), (15, 26)]),
            ][step]
            active &= r[keep]
            for x in active:
                for j, (u, v) in enumerate(private):
                    log[x][j] += (x in r[u], x in r[v])


def check_path(streams, seq):
    offsets = [0] * len(streams)
    cols = []
    for mask in seq:
        assert 0 < mask < 1 << len(streams)
        col = [0] * len(streams)
        for i in range(len(streams)):
            if mask & (1 << i):
                offsets[i] += 1
                col[i] = offsets[i]
        cols.append(tuple(col))
    assert offsets == list(map(len, streams))
    loss = 0
    for i, j in combinations(range(len(streams)), 2):
        last = 0
        for col in cols:
            x, y = col[i], col[j]
            if x and y:
                loss += 5 * (streams[i][x - 1] != streams[j][y - 1])
                last = 0
            elif x or y:
                direction = 1 if x else -1
                loss += 1 if direction == last else 4
                last = direction
    return loss, set(cols)


def test_weave_exhaustive_and_long_repeats():
    def paths(rest):
        if not any(rest):
            yield []
            return
        for take in product(*[range(2) if t else [0] for t in rest]):
            if any(take):
                for tail in paths([x - y for x, y in zip(rest, take)]):
                    yield [sum(b << i for i, b in enumerate(take)), *tail]

    for strings in (
        ["AB", "B", "A"],
        ["AA", "A", "AB"],
        ["BB", "AB", "BA"],
        ["B", "A", "BA", "C"],
    ):
        solutions = [
            (check_path(strings, s), s) for s in paths(list(map(len, strings)))
        ]
        best = min(a for (a, _), _ in solutions)
        opt = [(s, cols) for (loss, cols), s in solutions if loss == best]
        fixed = set.intersection(*(cols for _, cols in opt))
        assert align(strings) == [
            best,
            len(opt),
            min(s for s, _ in opt),
            sorted(map(list, fixed)),
        ]
    tid = "long-evidence-weave-5101"
    data = json.loads((TASKS / tid / "workspace" / "cues.json").read_bytes())
    result = answer(tid)
    assert result["R11"][:2] == [36 * 4 * 4, 2**36]
    for key, (loss, _, path, common) in result.items():
        observed, cols = check_path(data[key], path)
        assert observed == loss and set(map(tuple, common)) <= cols
