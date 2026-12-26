"""Input reconstruction and independent checks for the DSH Bench v6 panel."""

import csv
import re
from functools import lru_cache, reduce
from operator import and_, or_
from itertools import permutations, combinations, product
import openpyxl
import io
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tools")]
import answers
import gen_v6_data
import diagnose_v6
import grade
import leakcheck
import prompting
import suites


def hidden(tid, name="expected.json"):
    return json.loads(answers.hidden_from_pack(TASKS, tid)[name])


def reference(name):
    scope = {"__name__": "reference"}
    tid = f"code-algo-{name}-0"
    exec(answers.hidden_from_pack(TASKS, tid)["reference/solution.py"], scope)
    return scope["solve"]


def test_coverage():
    ids = suites.load_suite("agent-v6")["task_ids"]
    info = [json.loads((TASKS / tid / "task.json").read_bytes()) for tid in ids]
    assert len(info) == len({t["cluster"] for t in info}) == 8
    assert Counter(t["dimension"] for t in info) == dict.fromkeys(
        ("编程", "日常办公", "知识", "长任务注意力"), 2
    )
    assert sum("revision_prompt" in t for t in info) == 4
    for t in info:
        assert (
            t["role"] == "suite" and t["batch"] == "agent_v6" and "CC0" in t["license"]
        )
        assert t["timeout_s"] == 1800 and not leakcheck.check_task(
            str(TASKS / t["task_id"])
        )
        if "revision_prompt" in t:
            assert t["revision_prompt"] not in prompting.render(t)
            assert t["revision_prompt"] in prompting.revision(t)


def test_tandem():
    solve = reference("tandem")
    rng = random.Random(6101)
    for n in range(1, 26):
        s = "".join(rng.choices("abc"[: 1 + n % 3], k=n))
        rows = []
        correct = []
        for l in range(n):
            for r in range(l + 1, n + 1):
                rows.append(f"{l + 1} {r}")
                pos = defaultdict(list)
                for a in range(l, r):
                    for b in range(a + 1, r + 1):
                        pos[s[a:b]].append(a)
                found = [(len(k), v[1] - v[0]) for k, v in pos.items() if len(v) == 2]
                correct.append(
                    f"{len(found)} {sum(x for x, d in found)} {sum(x * d for x, d in found)}"
                )
        data = "\n".join([f"{n} {len(rows)}", s, *rows])
        assert solve(io.BytesIO(data.encode()).readline).splitlines() == correct


def route_enumeration(board, costs):
    """Grow one whole path at a time, without using frontier states."""
    w = len(board[0])
    cells = {i: c for i, c in enumerate("".join(board)) if c != "#"}
    pairs = sorted(set(cells.values()) - {"."})
    targets = [[i for i, c in cells.items() if c == letter] for letter in pairs]
    masks = [1, 2, 4, 8, 3, 5, 9, 6, 10, 12]
    used = {}
    solutions = []

    def walk(pair, i, incoming):
        if i == targets[pair][1]:
            used[i] = incoming
            if pair + 1 < len(targets):
                walk(pair + 1, targets[pair + 1][0], 0)
            elif len(used) == len(cells):
                seq = tuple(masks.index(used[x]) for x in cells)
                solutions.append((sum(line[k] for line, k in zip(costs, seq)), seq))
            del used[i]
            return
        for j, mask, back in [
            (i - w, 1, 4),
            (i + 1, 2, 8),
            (i + w, 4, 1),
            (i - 1, 8, 2),
        ]:
            if mask in (2, 8) and j // w != i // w:
                continue
            if (
                j in used
                or j not in cells
                or (cells[j] != "." and j != targets[pair][1])
            ):
                continue
            used[i] = incoming | mask
            walk(pair, j, back)
            del used[i]

    walk(0, targets[0][0], 0)
    if not solutions:
        return "NONE"
    lo, seq = min(solutions)
    rows = [f"{lo} {sum(c == lo for c, v in solutions)}", "".join(map(str, seq))]
    for i in range(len(costs)):
        line = []
        for k in range(10):
            c = [c for c, v in solutions if v[i] == k]
            line.append(f"{min(c)}/{c.count(min(c))}" if c else "X")
        rows.append(" ".join(line))
    return "\n".join(rows)


def small_grids(solve):
    rng = random.Random(913)
    for i in range(100):
        h, w = rng.randint(2, 4), rng.randint(2, 4)
        pairs = "AABBCC"[: 2 * (1 + i % min(3, h * w // 2))]
        items = list(pairs) + rng.choices("....#", k=h * w - len(pairs))
        rng.shuffle(items)
        board = ["".join(items[j : j + w]) for j in range(0, h * w, w)]
        costs = [
            rng.choices(range(-1, 2), k=10) if i % 3 else [0] * 10
            for c in items
            if c != "#"
        ]
        data = "\n".join([f"{h} {w}", *board, *[" ".join(map(str, r)) for r in costs]])
        assert solve(io.BytesIO(data.encode()).readline) == route_enumeration(
            board, costs
        ), data


def test_mosaic():
    small_grids(reference("mosaic"))


def test_rotation_and_delivery(tmp_path):
    ids = gen_v6_data.generate(tmp_path, 6101)
    assert len(ids) == 6
    assert set(ids) == {
        t
        for t in suites.load_suite("agent-v6")["task_ids"]
        if not t.startswith("code-")
    }
    for tid in ids:
        directory = tmp_path / tid

        def compare_file(a, b):
            if a.suffix == ".xlsx":

                def values(source):
                    return {
                        ws.title: list(ws.values)
                        for ws in openpyxl.load_workbook(io.BytesIO(source))
                    }

                assert values(a.read_bytes()) == values(b)
            else:
                assert a.read_bytes() == b

        for path in (TASKS / tid).rglob("*"):
            if path.is_file():
                compare_file(
                    directory / path.relative_to(TASKS / tid), path.read_bytes()
                )
        for name, b in answers.hidden_from_pack(TASKS, tid).items():
            compare_file(directory / "hidden" / name, b)
    tid = "know-case-folio-6101"
    answer = hidden(tid)["json"]
    answer["draft"]["gaps"]["1-01"][0] += 1
    (tmp_path / "delivery.json").write_bytes(json.dumps(answer).encode())
    stats = diagnose_v6.diagnose(TASKS / tid, tmp_path)["diagnostics_only"]
    assert stats["初稿强制差额"] == {"correct": 47, "total": 48}
    assert stats["修订整稿"]["correct"] == 1
    assert not grade.grade(str(TASKS / tid), str(tmp_path))["pass"]


def bit_columns(n):
    """Bit t is set in column j if subset t contains member j."""
    size = 1 << n
    all_bits = (1 << size) - 1
    return all_bits, [all_bits // ((1 << (1 << j)) + 1) << (1 << j) for j in range(n)]


def test_appeal_records():
    # Read the text independently, with indices in mention order. Each mask
    # represents all subsets at once, including the empty subset.
    tid = "long-evidence-appeals-6101"
    base = TASKS / tid / "workspace"
    labels = {
        row[0]: row[1:]
        for row in list(
            csv.reader((base / "分厅.csv").read_text(encoding="utf-8-sig").splitlines())
        )[1:]
    }
    evidence = defaultdict(dict)
    patterns = [
        ("所提案子", (1, 0)),
        ("要求将", (1, 0)),
        ("名单上", (1, 0)),
        ("前者为", (1, 0)),
        ("各送", (0, 1)),
        ("是否认可", (1, 0)),
        ("代为", (1, 2)),
        ("批驳", (0, 1)),
        ("点名", (0, 2)),
        ("受驳方", (1, 0)),
        ("互换", (1, 0)),
        ("联署", (0, 1, 2)),
        ("联合质疑", (1, 2, 0)),
        ("三方中", (1, 2, 0)),
        ("进场", (0, 2, 1)),
        ("意见不合", (0, 2, 1)),
        ("收件人", (1, 2, 0)),
        ("拆开", (0, 1, 2)),
        ("先签", (0, 1, 2)),
    ]
    for fn in (base / "收件").glob("*.txt"):
        for line in fn.read_text(encoding="utf8").splitlines():
            time, ref, text = line.split(maxsplit=2)
            hall = ref[:3]
            cancel = re.search(r"H\d\d\.\d{6}", text)
            if cancel:
                value = cancel[0]
            else:
                chars = [labels[hall].index(c) for c in text if c in labels[hall]]
                order = next((order for key, order in patterns if key in text), (0, 1))
                value = tuple(chars[j] for j in order)
            evidence[hall][ref] = int(time), value
    all_sets, bits = bit_columns(16)
    expected = hidden(tid)["json"]
    assert len(evidence) == 18
    for hall, records in evidence.items():
        assert len(records) == 200
        for end in (100, 200):
            blocks = defaultdict(list)
            for code, (time, v) in records.items():
                if time <= end and isinstance(v, str):
                    blocks[v].append(code)

            @lru_cache(None)
            def active(code):
                return not any(active(x) for x in blocks[code])

            rules = [
                v
                for x, (t, v) in records.items()
                if t <= end and not isinstance(v, str) and active(x)
            ]
            hits = [0] * 16
            for *left, right in rules:
                hits[right] |= reduce(and_, (bits[c] for c in left))
            free = complete = all_sets
            for member, attacked in zip(bits, hits):
                free &= ~(member & attacked)
                complete &= member | attacked
            for *left, right in rules:
                free &= ~bits[right] | reduce(or_, (hits[c] for c in left))
            good = []
            bitmap = free
            while bitmap:
                x = bitmap.bit_length() - 1
                good.append(frozenset(chr(65 + j) for j in range(16) if x >> j & 1))
                bitmap ^= 1 << x
            maximal = [x for x in good if not any(x < y for y in good)]
            core = frozenset.intersection(*maximal)
            small = [x for x in good if x <= core]
            width = max(map(len, small))
            strings = lambda a: sorted("".join(sorted(v)) for v in a)
            assert expected[hall][str(end)] == dict(
                defended=len(good),
                cover=bin(complete & free).count("1"),
                maximal=strings(maximal),
                inner=strings(x for x in small if len(x) == width),
            )


def test_conclave_bit_tables():
    # One bit for each complete voting record. Compose the allowed records by
    # intersection of letters or pinned colours, independently of violations.
    tid = "know-case-conclave-6101"
    base = TASKS / tid / "workspace"
    saved = hidden(tid)["json"]
    everyone, seats = bit_columns(14)
    a, b, c, d, e, f, g, h, i, j, k, l, m, n = seats

    def tally(group):
        by = [everyone]
        for x in group:
            by = [(z & ~x) | (y & x) for z, y in zip(by + [0], [0] + by)]
        return by

    def ge(group, threshold):
        return reduce(or_, tally(group)[threshold:])

    ok = ge(seats[:7], 4) & ge(seats[7:], 4) | ge(seats, 9) & a & n
    cases = defaultdict(dict)
    rows = csv.reader((base / "签署.csv").read_text(encoding="utf-8-sig").splitlines())
    next(rows)
    for name, no, person, letter, black, white in rows:
        cases[name][letter] = int(no), [int(black), int(white)]
    group = tally([c, d, e, f])
    last = tally([k, l, m, n])
    first = k & ~(e & j)
    count = 0
    for name, notes in cases.items():
        pool = sorted(notes)
        masks = []
        for ch, x in zip(pool, seats):
            no = notes[ch][0]
            rule = [
                ~x | a ^ f,
                ((c ^ h) | (h ^ m)) & (x ^ b) ^ everyone,
                ~(x ^ e ^ d ^ i ^ j),
                x ^ l | g | n,
                ~(x ^ (first | ~h)),
                ~(x ^ ((a ^ b) & m | ~(a ^ b) & ~c)),
                x | ~d | f,
                ~(x ^ (last[4] | last[3] | last[2] & (e ^ g))),
                ~x | ~(i ^ h) | ~(a ^ b ^ j),
                ~(
                    x
                    ^ (
                        (group[0] | group[1]) & g
                        | group[2] & a
                        | (group[3] | group[4]) & ~g
                    )
                ),
                x ^ n ^ b ^ l,
                ~(a | n) | (x ^ k) | (x ^ m),
                ~(x ^ j) | h ^ d,
                ~(x ^ ((g & ~e) | (~k & b))),
            ][no - 1] & everyone
            change = {
                1: x | ~(a ^ f),
                4: ~(g | n) | ~(x ^ l),
                7: d | ~(x | f),
                9: ~(x ^ (~(i ^ h) & ~(a ^ b ^ j))),
                12: (a | n) | (m ^ k),
                14: ~(x ^ ((g & ~e) ^ (~k & b))),
            }.get(no, rule) & everyone
            masks.append((rule, change))
        stats = [Counter(), Counter()]
        wins = [defaultdict(list), defaultdict(list)]
        flow = [[0] * 4 for _ in range(4)]
        for size in range(4):
            for who in combinations(range(14), size):
                free = [
                    reduce(
                        and_,
                        (r[phase] for ltr, r in enumerate(masks) if ltr not in who),
                    )
                    for phase in range(2)
                ]
                for votes in product((0, 1), repeat=size):
                    record = everyone
                    fee = 0
                    tag = ""
                    for u, v in zip(who, votes):
                        fee += notes[pool[u]][1][v]
                        tag += pool[u] + str(v)
                        record &= seats[u] if v else ~seats[u]
                    types = []
                    for phase, z in enumerate(free):
                        bits = z & record
                        hits = bits & ok
                        cls = (
                            0
                            if not bits
                            else 1
                            if not hits
                            else 3
                            if hits == bits
                            else 2
                        )
                        stats[phase][cls] += 1
                        types.append(cls)
                        if not size:
                            item = saved[("draft", "revision")[phase]][name]
                            assert item["free"] == [
                                bin(bits).count("1"),
                                bin(hits).count("1"),
                            ]
                        if cls == 3:
                            wins[phase][fee, -bin(bits).count("1")].append(tag or "-")
                    flow[types[0]][types[1]] += 1
                    count += 1
        assert flow == saved["revision"][name]["flow"]
        for phase, key in enumerate(("draft", "revision")):
            item = saved[key][name]
            assert item["counts"] == [stats[phase][x] for x in range(4)]
            price, support = min(wins[phase], default=(-1, 0))
            assert (price, -support, sorted(wins[phase][price, support])) == (
                item["fee"],
                item["support"],
                item["plans"],
            )
    assert count == 6 * 3305


def test_repertory_by_common_floor(tmp_path):
    import shutil
    import audit_office_exec

    task = TASKS / "office-self-repertory-6101"
    work = tmp_path / "plan"
    shutil.copytree(task / "workspace", work)
    audit_office_exec.s_repertory(work)
    g = grade.grade(str(task), str(work))
    assert g["pass"] and g["detail"]["cells"] == 1044
    path = work / "output.xlsx"
    book = openpyxl.load_workbook(path)
    book["换剧"]["G163"].value += 1
    book.save(path)
    assert not grade.grade(str(task), str(work))["pass"]


def folio_flags(volume, word, rev):
    # Re-read each note as a property of an ordered row of motifs.
    a, b, c, d, e, f, g = [word.index(t) + 1 for t in "梅兰竹菊松荷菱"]
    table = word[::-1] if volume % 2 == 0 else word
    flowers = {a, b, d, f}
    if volume == 1:
        return [
            a < b < c,
            abs(e - g) - abs(d - f) == 1,
            g - 1 < 7 - a,
            (b <= 3 or abs(c - d) > 1) if rev else (abs(c - d) == 1 or b > 3),
            a < e < f,
            len(flowers.intersection({1, 3, 5, 7}) - {a}) == 1,
            not (min(a, g) < c < max(a, g)),
            abs(e - b) == 2 and not min(b, e) < f < max(b, e),
            {d, f} == {g - 1, g + 1} if rev else ("菱荷" in word or "菊菱" in word),
            len({a, b, c} & {1, 2, 3}) < 2,
            (max(c, a) < 4 < e or e < 4 < min(c, a)),
            d == 8 - c,
        ]
    if volume == 2:
        return [
            b == 8 - f,
            "松梅竹" in word if rev else c - a == 2 and not a < e < c,
            f - 1 >= 2 * (7 - d),
            a > g > b,
            (abs(c - d) - 1) % 2 == 1 or b < e,
            word[3] in "梅松",
            abs(f - g) == 1 and abs(c - g) > 1,
            abs(b - max(a, c, d)) == 1,
            min(e, d) < f < max(e, d),
            "菱" in table[-3:] if rev else "菱" not in table[:3],
            len(flowers & {1, 2}) == 1 and not flowers & {6, 7},
            len({a < b, f < d, e < c}) == 2,
        ]
    if volume == 3:
        return [
            min(a, e) < c < max(a, e),
            b + e == d + g,
            sorted([a, f, g]) in ([1, 3, 5], [2, 4, 6], [3, 5, 7]),
            min(d, 8 - d) >= min(c, 8 - c),
            abs(b - a) != 1 or f == 7,
            len(flowers & {1, 2, 3}) == 1 + len(flowers & {5, 6, 7}),
            max(e, g) % 2 != c % 2 if rev else min(e, g) % 2 == c % 2,
            min(b, f) < d < max(b, f) and not min(b, f) < c < max(b, f),
            2 <= e <= 6 and len(flowers & {e - 1, e + 1}) == 1,
            "菱菊" in table and table.index("荷") > table.index("菊"),
            len([x for x in flowers if x >= b]) >= 3,
            abs(d - 4) <= abs(c - 4) < abs(a - 4)
            if rev
            else abs(d - 4) < abs(c - 4) <= abs(a - 4),
        ]
    non = [x for x in table if x in "竹松菱"]
    later = sorted(x for x in flowers if x > b)
    return [
        a in (2, 3),
        table.index("菊") < table.index("荷") or c < g,
        (f < b) ^ (c < d),
        max(flowers) > max(e, g, c),
        non[0 if rev else 1] == "竹",
        table.index("梅") + 1 == d,
        len(later) == 2 and later[-1] == later[0] + 1,
        abs(b - g) < abs(f - g),
        a - c == 3,
        bool({e, d} & {1, 4, 7}),
        sum(min(d, f) < x < max(d, f) for x in ((e, c, g) if rev else (a, b))) == 1,
        table.index("松") + 1 < table.index("兰")
        and table.index("兰") + 1 < table.index("菱"),
    ]


def test_folio_exact_union():
    """Independent additive DP on the actual union of failed authors."""
    tid = "know-case-folio-6101"
    answer = hidden(tid)["json"]

    def fee(mask):
        return sum(costs[i] for i in range(6) if mask >> i & 1)

    def merge(parts):
        states = {0: (0, 1, "")}
        for table in parts:
            combined = {}
            for m, (p, c, u) in states.items():
                for k, (v, d, w) in table.items():
                    key = m | k
                    old = combined.get(key)
                    if not old or v + p < old[0]:
                        combined[key] = (v + p, c * d, u + w)
                    elif v + p == old[0]:
                        combined[key] = (v + p, c * d + old[1], min(old[2], u + w))
            states = combined
        return states

    cats = []
    for phase in ("draft", "revision"):
        rev = phase == "revision"
        costs = [3, 4, 5, 7, 6, 5] if rev else [6, 4, 5, 7, 3, 5]
        parts = []
        data = []
        for book in range(1, 5):
            src = TASKS / tid / "workspace" / "散页" / f"第{book}册.txt"
            lines = src.read_text(encoding="utf8").splitlines()
            mapping = {s[0]: s[2] for s in lines[1].split()[1:]}
            rates = []
            for line in lines[2:]:
                _, name, w, _ = line.split()
                if rev and book in (2, 4) and name == "于":
                    name = "莫"
                    if w == "1":
                        w = "3"
                rates.append((1 << "白芮于纪连莫".index(name), int(w)))
            states = {}
            rows = []
            for labels in permutations("ABCDEFG"):
                key = "".join(labels)
                truth = folio_flags(book, "".join(mapping[t] for t in key), rev)
                bad = [x for ok, x in zip(truth, rates) if not ok]
                writers = reduce(or_, (entry[0] for entry in bad), 0)
                cost = sum(v for k, v in bad)
                rows.append((truth, writers, cost))
                old = states.get(writers)
                if not old or cost < old[0]:
                    states[writers] = (cost, 1, key)
                elif cost == old[0]:
                    states[writers] = (cost, old[1] + 1, min(old[2], key))
            parts.append(states)
            data.append(rows)
        whole = merge(parts)
        loss = min(fee(m) + r[0] for m, r in whole.items())
        opts = [r for m, r in whole.items() if fee(m) + r[0] == loss]
        expected = answer[phase]
        assert (loss, sum(x[1] for x in opts), min(x[2] for x in opts)) == (
            expected["loss"],
            expected["ways"],
            "".join(expected["order"]),
        )
        types = {}
        for v, rows in enumerate(data):
            others = merge(parts[:v] + parts[v + 1 :])
            rest = {
                m: min(other[0] + fee(m | p) for p, other in others.items())
                for m in parts[v]
            }
            for j in range(12):
                gaps = [
                    min(c + rest[m] - loss for truth, m, c in rows if truth[j] == k)
                    for k in (True, False)
                ]
                code = f"{v + 1}-{j + 1:02}"
                assert gaps == expected["gaps"][code], (
                    code,
                    gaps,
                    expected["gaps"][code],
                )
                types[code] = tuple(x == 0 for x in gaps)
        cats.append(types)
    assert (
        sorted(c for c in cats[0] if cats[0][c] != cats[1][c])
        == answer["revision"]["moved"]
    )


def perform(line, board, aliases, fix):
    # Use a single state string and parse references in the order spoken.
    speaker, text = line[0], line[2:-1].replace("我", line[0])
    assert speaker in aliases
    names = list(
        dict.fromkeys(fix.get(aliases[t], aliases[t]) for t in text if t in aliases)
    )
    at = [board.upper().index(c) for c in names]
    a, b = at[:2]
    c = at[-1]
    cards = list(board)

    def direction(i):
        return 1 if board[i].isupper() else -1

    def walk(src, dst, way):
        z = [src]
        while z[-1] != dst:
            z.append((z[-1] + way) % 16)
        return z

    def put(ix, seq):
        for pos, ltr in zip(ix, seq):
            cards[pos] = ltr

    def flip(ix):
        for i in ix:
            cards[i] = cards[i].swapcase()

    def swap(i, j):
        cards[i], cards[j] = cards[j], cards[i]

    def rev(ix):
        put(ix, [board[j] for j in ix[::-1]])

    if "方向照旧" in text:
        rev(walk(a, b, direction(a)))
    elif "中间的倒排" in text:
        part = walk(a, b, -direction(b))[1:-1]
        rev(part)
        flip(part)
    elif "挪到队末" in text:
        ix = walk(b, c, direction(a))[1:]
        put(ix, [board[j] for j in ix[1:] + ix[:1]])
    elif "提到队首" in text:
        ix = walk(a, c, -direction(b))[:-1]
        put(ix, [board[j] for j in ix[-1:] + ix[:-1]])
    elif "隔一张" in text:
        flip(walk(a, b, 1)[::2])
    elif "双数" in text:
        flip(walk(a, b, -1)[2::2])
    elif "较小座号" in text:
        swap(a, b)
        flip([max(a, b)])
    elif "落脚" in text:
        swap((b + direction(a) * int(re.search(r"\d+", text)[0])) % 16, c)
    elif "若重了" in text:
        hit = (a - direction(a) * (int(re.search(r"\d+", text)[0]) - 1)) % 16
        flip({b, hit})
    elif "若相同" in text:
        flip([a, b] if direction(a) == direction(b) else [c])
    elif "碰到" in text:
        if (b - a) % 16 > (c - a) % 16:
            b, c = c, b
        swap(a, c)
        flip([b])
    elif "原占" in text:
        rev([j for j in walk(b, c, direction(a)) if direction(j) == direction(a)])
    elif "最前" in text:
        ix = walk(a, b, -1)
        put(
            ix,
            [
                board[j]
                for d in (-direction(c), direction(c))
                for j in ix
                if direction(j) == d
            ],
        )
    elif "正中" in text:
        ix = walk(a, c, direction(b))
        if len(ix) % 2:
            flip([ix[len(ix) // 2]])
        else:
            rev(ix)
    elif "唯独" in text:
        flip(set(walk(a, b, 1)[1:-1]) - {c})
    elif "两两" in text:
        ix = walk(b, c, -direction(a))
        for x, y in zip(ix[::2], ix[1::2]):
            swap(x, y)
    else:
        raise ValueError(text)
    return "".join(cards)


def test_prompts_from_booklets():
    tid = "long-evidence-prompts-6101"
    source = TASKS / tid / "workspace"
    rows = csv.reader(
        (source / "台账.csv").read_text(encoding="utf-8-sig").splitlines()
    )
    next(rows)
    stages = defaultdict(dict)
    for page in (source / "提词").glob("*.txt"):
        for line in page.read_text(encoding="utf8").splitlines():
            site, seq, cue = line.split()
            stages[site][int(seq)] = cue
    revision = json.loads((source.parent / "task.json").read_bytes())["revision_prompt"]
    updates = {
        k: (int(x), int(y), w)
        for k, x, y, w in re.findall(r"(R\d\d)  (\d+)—(\d+)  ([A-P]{3})", revision)
    }
    expected = hidden(tid)["json"]
    for site, board, *names in rows:
        aliases = dict(zip(names, "ABCDEFGHIJKLMNOP"))
        revised = board
        a, b, code = updates[site]
        mismatched = []
        update = expected["revision"][site]
        for i in range(1, 161):
            line = stages[site][i]
            board = perform(line, board, aliases, {})
            sub = dict(zip(code, code[1:] + code[0])) if a <= i <= b else {}
            if i % 11 == 0:
                line = re.sub(r"\d+", lambda m: str(17 - int(m[0])), line)
            revised = perform(line, revised, aliases, sub)
            if board != revised:
                mismatched.append(i)
            if i % 20 == 0:
                j = i // 20 - 1
                assert expected["draft"][site][j] == board
                assert update["boards"][j] == revised
                assert update["drift"][j] == sum(x != y for x, y in zip(board, revised))
        assert update["changed"] == len(mismatched)
        assert update["first"] == min(mismatched, default=0)


def test_vouchers_forward_allocation():
    from fractions import Fraction

    tid = "pipe-batch-vouchers-6101"
    source = TASKS / tid / "workspace"

    def read(name):
        return list(
            csv.reader((source / name).read_text(encoding="utf8").splitlines())
        )[1:]

    rev = json.loads((source.parent / "task.json").read_bytes())["revision_prompt"]
    updates = {
        (s, int(i)): (k, int(v))
        for s, i, k, v in re.findall(r"(V\d\d) (\d\d) (店|网) (\d+)", rev)
    }
    assert len(updates) == 48
    expected = hidden(tid)["json"]
    terms = {(s, c): (int(r), int(cap)) for s, c, r, cap in read("券额.csv")}
    entries = defaultdict(dict)
    for name, index, *values in read("销售.csv"):
        entries[name][int(index)] = values

    def possible(s):
        return all(len(set(s) & set(group)) <= 2 for group in ("ABCD", "EFGH", "IJKL"))

    def valid(s):
        if set("BH") <= set(s) and len(set(s) & set("IK")) != 1:
            return False
        if set("DL") <= set(s) and "E" not in s:
            return False
        return True

    for name, series in entries.items():
        old = "-" * 16
        for phase in ("draft", "revision"):
            updated = phase == "revision"
            history = defaultdict(list)
            prices = []
            for i in range(1, 17):
                buyer, status, hall, mode, fare, *data = series[i]
                start, end, gross, back = map(int, data)
                if updated and (name, i) in updates:
                    mode, back = updates[name, i]
                net = gross - back
                prior = history[buyer]
                offer = {}
                if net:
                    last = prior[-1] if prior else None
                    other = [t for t in prior if t[1] == mode]
                    previous = sum(t[2] for t in prior if not updated or t[3] == "正")
                    daily = sum(t[4] == end for t in prior)
                    rules = {}
                    rules["A"] = net >= 40 or (net >= 30 and status + mode == "老店")
                    rules["B"] = (
                        (len(prior) < 2 and (end != start or (not prior and back == 0)))
                        if updated
                        else (not prior and (fare == "正" or start <= end - 2))
                    )
                    rules["C"] = hall + mode in ("东网", "西店") or (
                        net >= 50 and status == "新"
                    )
                    rules["D"] = (
                        (gross >= back * 4 and hall + fare != "西折")
                        if updated
                        else (back * 4 < gross and start != end)
                    )
                    rules["E"] = (
                        (other[-1][0] != hall if other else mode == "店")
                        if updated
                        else (last[0] != hall if last else hall + fare == "东正")
                    )
                    rules["F"] = status + fare != "老折" and start < 6 <= end
                    rules["G"] = previous < (70 if updated else 80) <= previous + net
                    rules["H"] = end not in (4, 5, 6) or (
                        hall == "西" and (end != 5 or mode == "网")
                    )
                    rules["I"] = (
                        (mode == "店" and not prior) or (mode == "网" and prior)
                    ) and not (back > 0 and net <= 40)
                    rules["J"] = (
                        (daily % 2 == 0 and not (back and fare == "正"))
                        if updated
                        else (daily == 0 and (back > 0 or fare == "正"))
                    )
                    rules["K"] = last and ((last[2] > net) == (mode == last[1]))
                    k = [hall == "东", end > 5, back == 0]
                    rules["L"] = any(k) if status == "老" else k.count(True) == 2
                    for letter in sorted(rules):
                        if rules[letter]:
                            rate, cap = terms[name, letter]
                            offer[letter] = min(round(Fraction(rate * net, 100)), cap)
                    prior.append((hall, mode, net, fare, end))
                prices.append(offer)
            gold = expected[phase][name]
            assert ["".join(d) for d in prices] == gold["eligible"]
            states = {frozenset(): (0, 1, "")}
            for was, p in zip(old, prices):
                nxt = {}
                for used, (score, count, word) in states.items():
                    for letter, amount in dict(p, **{"-": 0}).items():
                        if letter in used:
                            continue
                        added = used if letter == "-" else used | {letter}
                        if not possible(added):
                            continue
                        value = score + amount - 3 * (was != "-" and was != letter)
                        prev = nxt.get(added)
                        if not prev or value > prev[0]:
                            nxt[added] = (value, count, word + letter)
                        elif value == prev[0]:
                            nxt[added] = (
                                value,
                                count + prev[1],
                                min(prev[2], word + letter),
                            )
                states = nxt
            best = max((v[0], len(key)) for key, v in states.items() if valid(key))
            winners = [
                v
                for key, v in states.items()
                if valid(key) and (v[0], len(key)) == best
            ]
            rep = min(w[2] for w in winners)
            assert (*best, rep, sum(w[1] for w in winners)) == (
                gold["net"],
                gold["used"],
                gold["allocation"],
                gold["ways"],
            )
            assert [p.get(c, 0) for c, p in zip(rep, prices)] == gold["amounts"]
            if updated:
                assert [
                    j + 1 for j, k in enumerate(old) if k != "-" and rep[j] != k
                ] == gold["withdrawn"]
            old = rep
