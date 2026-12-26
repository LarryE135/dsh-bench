"""Closed-world reference manuals, revisions, proofs, and exact measurements."""

from collections import Counter, defaultdict
from fractions import Fraction
from functools import lru_cache
from itertools import product

from . import shards, table


def instrument(rng):
    certs = []
    for j in range(36):
        lo = rng.randint(0, 70)
        certs.append(
            [
                f"K{j:02}",
                rng.choice("ABCD"),
                lo,
                lo + rng.randint(14, 51),
                rng.randint(0, 90),
                rng.randrange(4),
                rng.randint(-30, 30),
                rng.randint(930, 1090),
            ]
        )
    certs.append(["K99", "X", 0, 100, 0, 4, 0, 1000])
    records = []
    for j in range(85):
        batch = f"{j:03}"
        for pos in range(rng.randint(7, 14) if j >= 3 else 5):
            for rev in (1, 2) if j >= 3 and rng.randrange(4) == 0 else (1,):
                unit = rng.choice(["mm", "um"])
                row = [
                    batch,
                    pos,
                    rev,
                    rng.randrange(1, 126),
                    rng.choice("ABCDX"),
                    rng.randrange(1, 100),
                    rng.choice(["ok"] * 7 + ["bad"]),
                    unit,
                    rng.randint(3, 8) if unit == "mm" else rng.randint(3450, 7490),
                ]
                if j == 0:
                    row[3:] = [2, "A", 1, "bad", "um", 5000]
                if j in (1, 2):
                    row[3:] = [
                        2,
                        "X",
                        1,
                        "ok",
                        "um",
                        [3499, 3500, 3500, 3500, 3500][pos] + j - 1,
                    ]
                records.append(row)
    # Anchor both decisions at a half-integer boundary.
    for b, vals in [("085", [0, 3499, 3500, 7000]), ("086", [0, 3500, 3501, 7000])]:
        records.extend(
            [[b, i, 1, 1, "X", 1, "ok", "um", v] for i, v in enumerate(vals)]
        )
    ws = shards(
        rng,
        "observations",
        "batch position rev logged gauge day flag unit raw",
        records,
    )
    ws.update(
        shards(rng, "notices", "id gauge start end issued rank offset gain", certs, 4)
    )
    ws[
        "manual/01.md"
    ] = """机械尺寸复核，单位 um。按 batch 和 position 先取 logged 不超过 100 的最大 rev，后到版本不追认。每个原始批号均须报告，最新有效版本中 flag 非 ok 的先计 bad。其余按 02.md 选证，无证记 missing。为每条通过的记录累计所用证书次数。
1 mm 为 1000 um。先转为 um，减 offset，再乘 gain / 1000。全程精确计算。"""
    ws["manual/02.md"] = (
        """对所选记录，证书要求 gauge 相同，start ≤ day < end，且 issued ≤ 该记录 logged。依次取 rank 最大、issued 最新、id 字典序最小的证书。有效测量少于 4 时复测，均值为 null，状态 repeat。否则各去掉一个最小和最大读数，按剩余数值求算术平均。未取整均值在闭区间 [3500,6500] 内为 pass，否则 check。最后仅对输出的均值取最近整数，恰好一半选偶数。"""
    )
    by_id = {}
    groups = {row[0]: [] for row in records}
    invalid = Counter()
    evidence = Counter()
    for row in sorted(records, key=lambda r: r[2]):
        if row[3] <= 100:
            by_id[tuple(row[:2])] = row
    for batch, _, _, logged, gauge, day, flag, unit, raw in by_id.values():
        if flag != "ok":
            invalid["bad"] += 1
            continue
        good = [
            c for c in certs if gauge == c[1] and c[2] <= day < c[3] and c[4] <= logged
        ]
        if not good:
            invalid["missing"] += 1
            continue
        cid, _, _, _, _, _, off, gain = min(good, key=lambda c: (-c[5], -c[4], c[0]))
        evidence[cid] += 1
        groups[batch].append(
            Fraction((raw * (1000 if unit == "mm" else 1) - off) * gain, 1000)
        )
    checks = {}
    for b, v in groups.items():
        if len(v) < 4:
            checks[b] = [len(v), None, "repeat"]
        else:
            avg = sum(sorted(v)[1:-1]) / (len(v) - 2)
            checks[b] = [len(v), round(avg), "pass" if 3500 <= avg <= 6500 else "check"]
    return (
        "按 manual 两份说明处理 observations 和 notices。checks 把每个原始批号（包括零条有效读数）映射到 [有效数,取整均值或 null,状态]。invalid 和 evidence 分别是拒绝原因、证书 id 到次数的映射，仅列正数。保留批号前导零。",
        ws,
        {"checks": checks, "invalid": dict(invalid), "evidence": dict(evidence)},
    )


def charter(rng):
    areas = ["*", "N", "S", "NA", "NB", "SA", "SB"]
    rules = []
    for i in range(70):
        start = rng.randint(0, 50)
        rules.append(
            [
                f"R{i:02}",
                rng.choice(areas),
                rng.choice(["*", "a", "b"]),
                start,
                start + rng.randint(22, 95),
                rng.randint(0, 70),
                rng.randrange(3),
                rng.choice(["issue", "defer", "deny"]),
            ]
        )
    changes = []
    for j in range(90):
        changes.append(
            [
                j + 1,
                rng.choice(rules)[0],
                rng.randint(10, 99),
                rng.randint(0, 75),
                rng.choice(["pause", "resume"]),
            ]
        )
    cases = [
        [
            f"{i:04}",
            rng.choice(areas[3:]),
            rng.choice("ab"),
            rng.randrange(5, 98),
            rng.randrange(5, 100),
        ]
        for i in range(240)
    ]
    ws = shards(
        rng, "register", "id area kind start end published tier action", rules, 5
    )
    ws.update(shards(rng, "amendments", "seq id posted since op", changes, 6))
    ws["requests.csv"] = table("case area kind day asof", cases)
    ws["manual/original.md"] = (
        """虚构档案馆借阅。辖区代码按前缀表示隶属，* 为全部辖区，kind 为 * 时匹配全部类别。原规则要求 start ≤ day ≤ end 且 published ≤ asof。同一申请可匹配多条，先选辖区最具体者，再比 tier。无可用规则默认 defer。"""
    )
    ws["manual/revision.md"] = (
        """本通知于 40 日发布，申请 asof ≥ 40 且 day ≥ 25 时追溯适用。改为 start ≤ day < end。改为先选 tier 最大者，再选辖区最具体者。其他条款不变。"""
    )
    ws[
        "manual/appendix.md"
    ] = """两版均遵照本附件。辖区越长越具体，* 最宽。前两项并列，依次优先类别精确、published 最大、id 字典序最小。每条原规则独立执行勘误。只考虑 posted ≤ asof 且 since ≤ day 的同 id 记录，按 (posted,seq) 最大的最后指令决定是否暂停，pause 暂停，resume 恢复。无指令可用时未暂停。勘误不改变原规则发布日，也不把不匹配的规则变为匹配。
复核栏要记录忽略所有勘误时的首选规则，以及考虑勘误后的最终规则。请把两个首选不同的申请单独列出，即便动作相同也要记。"""
    result = {}
    diff = []
    for key, area, kind, day, cut in cases:
        revised = day >= 25 and cut >= 40
        options = []
        for ident, prefix, what, start, end, pub, tier, act in rules:
            if prefix != "*" and not area.startswith(prefix):
                continue
            if (
                what not in ("*", kind)
                or pub > cut
                or not start <= day <= end - int(revised)
            ):
                continue
            edits = [
                (p, s, o)
                for s, k, p, x, o in changes
                if ident == k and p <= cut and x <= day
            ]
            pause = bool(edits) and max(edits)[-1] == "pause"
            depth = len(prefix) if prefix != "*" else 0
            primary = (-tier, -depth) if revised else (-depth, -tier)
            options.append((primary, what == "*", -pub, ident, act, pause))
        options.sort()
        previous = options[0][3] if options else None
        winner = next((x for x in options if not x[-1]), None)
        final = winner[3] if winner else None
        result[key] = [previous, final, winner[4] if winner else "defer"]
        if previous != final:
            diff.append(key)
    return (
        "按 manual 内的原文、修订和附件核验 requests.csv，规则与勘误分别在 register、amendments。decisions 将 case 映射到 [忽略勘误的首选 id,最终 id,最终动作]，无规则 id 写 null。changed 为发生首选变化的 case 字典升序列表。",
        ws,
        {"decisions": result, "changed": sorted(diff)},
    )


def grammar(rng):
    entries = []
    for k in "ABCS":
        for leaf in "abc":
            if k != "S" and (leaf.upper() == k or rng.random() < 0.65):
                entries.append([f"T{len(entries):02}", k, leaf, rng.randint(0, 2)])
    rules = []
    for a, b in product("ABCS", repeat=2):
        for c in rng.sample(list("ABCS"), 2):
            rules.append([f"R{len(rules):02}", c, a, b, rng.randint(0, 2)])
    # Distinct sources may justify exactly the same rewrite.
    rules.append(["R99", *rules[0][1:]])
    terms = [
        [f"Q{i:03}", "".join(rng.choices("abc", k=rng.randint(5, 14)))]
        for i in range(34)
    ]
    terms.extend([["Q088", "a"], ["Q089", "abcba"], ["Q090", "acaab"]])
    ws = shards(rng, "rules", "id out left right cost", rules, 5)
    ws["lexicon.csv"] = table("id out token cost", entries)
    ws["corpus.csv"] = table("id text", terms)
    ws[
        "handbook.md"
    ] = """归档符号释读。text 的每个字符是一个词，必须全部使用且顺序不变。先用词典将每个字符赋予一种 out，再用规则把相邻两段（左类为 left，右类为 right）合成一个 out，形成有序二叉树。最终根必须为 S。没有空段。代价为树上所有词典行和规则行的 cost 之和。
同一棵树按不同时间顺序合并只算一次。切分点、任一子树或所选行 id 不同均为不同树，等价规则不能先去重。只统计最小代价的树。证据序列按树的前序生成，先列根使用的行 id，再列完整左子树、完整右子树，叶仅列词典行 id。多种最优树时取整个 id 列表字典序最小者。"""

    @lru_cache(None)
    def parse(text):
        options = defaultdict(list)
        if len(text) == 1:
            for ident, k, t, w in entries:
                if t == text:
                    options[k].append((w, 1, [ident]))
        for cut in range(1, len(text)):
            l, r = parse(text[:cut]), parse(text[cut:])
            for ident, k, a, b, w in rules:
                if a in l and b in r:
                    x, m, lp = l[a]
                    y, n, rp = r[b]
                    options[k].append((x + y + w, m * n, [ident] + lp + rp))
        out = {}
        for k, choices in options.items():
            cost = min(v[0] for v in choices)
            winners = [v for v in choices if v[0] == cost]
            out[k] = [cost, sum(v[1] for v in winners), min(v[2] for v in winners)]
        return out

    proofs = {i: parse(t).get("S", [None, 0, []]) for i, t in terms}
    return (
        "用 handbook.md、lexicon.csv 和 rules 全部条目释读 corpus.csv。只输出 proofs，将每条文本 id 映射到 [最小代价,最优树总数,证据序列]。不能完整释读写 [null,0,[]]。",
        ws,
        {"proofs": proofs},
    )


def catalog(rng):
    # Signed offsets with inconsistent old reports. Priority determines the admitted forest.
    names = [f"P{i:02}" for i in range(24)]
    offsets = {k: rng.randrange(-1000, 1000) for k in names}
    notes = []
    for i in range(130):
        a, b = rng.sample(names[:-1], 2)
        for ver in range(1, rng.randint(2, 4)):
            delta = offsets[b] - offsets[a] + rng.choice([0, 0, 0, 0, 1, -1])
            notes.append(
                [
                    f"D{i:03}",
                    ver,
                    rng.randrange(1, 100),
                    a,
                    b,
                    delta,
                    rng.randrange(4),
                    rng.choice(["ok"] * 8 + ["void"]),
                ]
            )
    ws = shards(rng, "reports", "id ver issued a b delta rank state", notes)
    checks = [[f"Q{i:03}", *rng.sample(names, 2)] for i in range(56)]
    ws["checks.csv"] = table("id x y", checks)
    ws[
        "archive.md"
    ] = """校订不同影印本的页码。报告声称 b 的页码减 a 的页码为 delta。针对每个截至日，先筛 issued 不晚于当日，再按 id 选择 ver 最大的版本，最后删除所选版本为 void 的报告。按 rank 大者、issued 早者、id 字典序小者优先依次审查。
若两本尚未连通，采信这条线索作为桥。若已连通就与现有桥推导的差值比对，相同仅做旁证，不同记入冲突。旁证和冲突都不能加入桥或推翻在先记录。每个截至日从头建立证据，不能沿用昨日冲突。"""
    ws["proof.md"] = (
        """每条查询给出 y 减 x 的页码差。从 x 沿唯一桥路径走向 y，同行方向走 a 到 b 给 id 加前缀 +，反向加前缀 -，证据列表按行走顺序列出。无桥路径则差值为 null 且证据为空列表。"""
    )

    def resolve(day):
        accepted = defaultdict(list)

        def find(x, y):
            todo = [(x, 0, [])]
            seen = set()
            while todo:
                k, v, p = todo.pop()
                if k == y:
                    return [v, p]
                seen.add(k)
                todo.extend(
                    (dest, v + d, p + [edge])
                    for dest, d, edge in accepted[k]
                    if dest not in seen
                )
            return [None, []]

        current = {}
        for row in notes:
            if row[2] <= day and (row[0] not in current or row[1] > current[row[0]][1]):
                current[row[0]] = row
        bad = []
        for ident, _, _, a, b, n, _, state in sorted(
            current.values(), key=lambda v: (-v[6], v[2], v[0])
        ):
            if state == "void":
                continue
            value, _ = find(a, b)
            if value is None:
                accepted[a].append((b, n, "+" + ident))
                accepted[b].append((a, -n, "-" + ident))
            elif n != value:
                bad.append(ident)
        return {"conflicts": bad, "checks": {i: find(a, b) for i, a, b in checks}}

    return (
        "按 archive.md 和 proof.md 处理 reports 以及 checks.csv。分别在第 29、61、95 日重建，顶层只有 snapshots，依日期先后列三个对象，各含 conflicts（冲突报告 id，按审查顺序）与 checks（查询 id 到 [差值或 null,带符号证据列表]）。",
        ws,
        {"snapshots": [resolve(t) for t in (29, 61, 95)]},
    )
