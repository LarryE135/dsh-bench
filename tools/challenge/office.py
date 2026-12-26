"""Two workbook reconciliations and two constrained planning exercises."""

import io
import re
import zipfile
from collections import Counter
from datetime import datetime
from functools import lru_cache
from itertools import combinations

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from . import shards, table


def workbook(sheets):
    """Pin XML dates and ZIP timestamps, including the modified date updated by openpyxl."""
    wb = Workbook()
    wb.remove(wb.active)
    wb.properties.creator = wb.properties.lastModifiedBy = "Anonymous"
    wb.properties.created = datetime(2001, 1, 1)
    for name, rows in sheets.items():
        ws = wb.create_sheet(name)
        for row in rows:
            ws.append(row)
        ws.freeze_panes = "B2"
        for c in ws[1]:
            c.font = Font(name="Calibri", bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", fgColor="24545C")
            ws.column_dimensions[c.column_letter].width = 17
    buf = io.BytesIO()
    wb.save(buf)
    out = io.BytesIO()
    with zipfile.ZipFile(buf) as src, zipfile.ZipFile(out, "w") as dst:
        for name in sorted(src.namelist()):
            raw = src.read(name)
            if name == "docProps/core.xml":
                raw = re.sub(
                    rb"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", b"2001-01-01T00:00:00Z", raw
                )
            dst.writestr(
                zipfile.ZipInfo(name, (2001, 1, 1, 0, 0, 0)),
                raw,
                compress_type=zipfile.ZIP_DEFLATED,
            )
    return out.getvalue()


def matrices(sheets):
    # Each first column is a stable entity key. The user fills every remaining non-header cell.
    template = {}
    regions = []
    for title, rows in sheets.items():
        template[title] = [rows[0]] + [[r[0]] + [None] * (len(r) - 1) for r in rows[1:]]
        regions.append(f"'{title}'!B2:{get_column_letter(len(rows[0]))}{len(rows)}")
    return workbook(template), (next(iter(sheets)), ",".join(regions), workbook(sheets))


def rebates(rng):
    stores = [f"S{i:02}" for i in range(16)]
    sales = []
    for i in range(900):
        site = rng.choice(stores[:-1])
        day = rng.randrange(180)
        for rev in range(1, rng.randint(2, 5)):
            if rev > 1 and rng.randrange(3) == 0:
                site = rng.choice(stores[:-1])
            sales.append(
                [
                    f"R{i:04}",
                    rev,
                    rng.randrange(63, 237),
                    site,
                    day,
                    rng.randint(50, 4100),
                    rng.choice(["ok"] * 7 + ["void"]),
                ]
            )
    rng.shuffle(sales)
    policy = {
        k: [rng.randint(230, 380), rng.randint(40, 80), rng.randint(3, 6)]
        for k in stores
    }

    def snapshot(cut):
        current = {}
        for row in sales:
            if row[2] <= cut and (row[0] not in current or row[1] > current[row[0]][1]):
                current[row[0]] = row
        gross = Counter()
        for _, _, _, k, day, x, state in current.values():
            if state == "ok":
                gross[k, day // 30] += x
        out = Counter()
        for k, (cap, threshold, boost) in policy.items():
            for q in [0, 3]:
                spent = total = 0
                for m in range(q, q + 3):
                    total += gross[k, m]
                    numer = 3 * total + boost * max(0, total - threshold * 100)
                    # Round this quarter's cumulative entitlement before taking the increment.
                    due = min(cap, (numer + 50) // 100)
                    out[k, m] = due - spent
                    spent = due
        return out

    first, final = snapshot(160), snapshot(220)
    sheets = {
        name: [["门店"] + [f"M{i}" for i in range(1, 7)] + ["合计"]]
        for name in ["核定", "差额"]
    }
    for k in stores:
        for idx, rows in enumerate(sheets.values()):
            row = [final[k, m] - idx * first[k, m] for m in range(6)]
            rows.append([k, *row, sum(row)])
    blank, answer = matrices(sheets)
    header = ["id", "rev", "posted", "shop", "day", "amount", "state"]
    ws = {
        "input.xlsx": blank,
        "imports.xlsx": workbook(
            {"东区": [header] + sales[::2], "西区": [header] + sales[1::2]}
        ),
        "rules/terms.csv": table(
            "shop cap threshold boost", [[k, *p] for k, p in policy.items()]
        ),
        "rules/settlement.md": """M1 至 M6 各 30 天，day 从 0 开始。两张导出表是同一流水的分片。
每个快照先筛 posted 不晚于截止日，再跨表按 id 取最大 rev，最后去掉 void。记录的店号和金额可能被修订，均以选中行为准。按 day 的所属月记账，不额外筛 day。
每店每三个月清零一次累计值。令 X 为本季截至该月末的累计 amount。季内累计应得为 (3X + boost × max(0, X − 100 × threshold)) / 100，先按四舍五入到整数（恰好半向上），再以 cap 为上限。本月应得为季内累计应得减上月底同季累计应得，季初前值取零。单位均为分。""",
    }
    return (
        "按 rules 下的结算办法和门店条款，用 imports.xlsx 的全部分片重做两次月结。在核定页填截止日 220 的各店每月应得，差额页填该结果减截止日 160 重算结果。合计列各自横向求和。没有流水的店也要逐格填零。",
        ws,
        answer,
    )


def roster(rng):
    staff = [f"W{i:02}" for i in range(15)]
    shifts = []
    for i in range(490):
        start = rng.randrange(-14, 7 * 96)
        shifts.append(
            [
                f"H{i:04}",
                rng.choice(staff[:-1]),
                rng.choice("ABCD"),
                start,
                start + rng.randrange(2, 33),
                rng.randrange(1, 5),
            ]
        )
    rests = []
    for _ in range(240):
        _, who, _, a, b, _ = rng.choice(shifts)
        lo = rng.randint(a - 2, b)
        rests.append([who, lo, lo + rng.randint(2, 14)])
    rng.shuffle(shifts)
    excluded = {(k, t) for k, a, b in rests for t in range(a, b)}
    owner = {}
    for ident, k, d, a, b, priority in sorted(shifts, key=lambda r: (r[5], r[0])):
        for t in range(max(0, a), min(b, 672)):
            if (k, t) not in excluded:
                owner.setdefault((k, t), d)
    pay = Counter()
    normal = Counter()
    for (k, t), d in sorted(owner.items()):
        day = t // 96
        extra = normal[k, day] >= 24 or normal[k, "week"] >= 112
        if not extra:
            normal[k, day] += 1
            normal[k, "week"] += 1
        pay[k, d, int(extra)] += 15
    sheets = {}
    for flag, name in enumerate(["常规", "加时"]):
        sheets[name] = [["工号", "A", "B", "C", "D", "合计"]]
        for k in staff:
            amounts = [pay[k, d, flag] for d in "ABCD"]
            sheets[name].append([k, *amounts, sum(amounts)])
    blank, answer = matrices(sheets)
    ws = {
        "input.xlsx": blank,
        "shifts.xlsx": workbook(
            {"安排": [["id", "worker", "team", "start", "stop", "priority"]] + shifts}
        ),
        "manual.md": """每 15 分钟为一格，周一第一个格为 0，每天 96 格。所有区间左闭右开，只核算 [0,672)。休息表对同一员工所有安排都有效，重叠休息合并扣除。
一个人同格只记一支队伍。排除休息后取 priority 数字最小的有效安排，再取 id 字典序最小者。跨天按格的实际日期处理。
按人逐格从早到晚入账。当天常规已满 24 格或本周常规已满 112 格时，本格记加时，否则记常规。加时格不占任何常规额度，日界只重置当日额度。""",
    }
    ws.update(shards(rng, "rests", "worker start stop", rests, 5))
    return (
        "核算本周员工在各队的时间。按 manual.md 处理 shifts.xlsx 和 rests 下的全部休息记录。常规、加时两页填写分钟数及各自行合计，没有工时也填零。",
        ws,
        answer,
    )


def round_table(options, base, feasible):
    n = len(base)

    def solve(bound):
        @lru_cache(None)
        def best(j, remaining):
            if j == n:
                return (0, []) if not any(remaining) else None
            if any(not (0 <= v <= n - j) for v in remaining):
                return None
            choices = []
            for vals, peak, cost in options[j]:
                if peak > bound:
                    continue
                tail = best(
                    j + 1,
                    tuple(a + b - v for a, b, v in zip(remaining, base[j], vals)),
                )
                if tail is not None:
                    choices.append((cost + tail[0], [vals] + tail[1]))
            return min(choices, default=None)

        return best(0, tuple(map(sum, zip(*feasible))))

    lo, hi = -1, 99
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if solve(mid) is None:
            lo = mid
        else:
            hi = mid
    cost, grid = solve(hi)
    return hi, cost, grid


def clearing(rng):
    quotas = []
    lines = []
    allocation = {}
    audit = {}
    for i in range(16):
        doc = f"C{i:02}"
        n = 6
        cells = []
        feasible = []
        for r in range(n):
            row = []
            bits = []
            for c in range(n):
                x = rng.randint(101, 9000)
                w = rng.randint(1, 5)
                if i == 0:
                    x, w = 150, 1
                if i == 1 and c == r:
                    x = 200
                row.append((x, w))
                bits.append(int(x % 100 != 0 and rng.random() < 0.5))
                lines.append([doc, r, c, x, w])
            cells.append(row)
            feasible.append(bits)
        base = [[x // 100 for x, w in row] for row in cells]
        row_tot = [sum(b) + sum(f) for b, f in zip(base, feasible)]
        col_tot = [sum(b) + sum(f) for b, f in zip(zip(*base), zip(*feasible))]
        quotas.extend([[doc, j, row_tot[j], col_tot[j]] for j in range(n)])
        options = []
        for j, row in enumerate(cells):
            candidates = []
            for cols in combinations(
                [c for c, (x, _) in enumerate(row) if x % 100], sum(feasible[j])
            ):
                values = [v + int(c in cols) for c, v in enumerate(base[j])]
                err = [abs(v * 100 - x) for v, (x, _) in zip(values, row)]
                candidates.append(
                    (values, max(err), sum(e * w for e, (_, w) in zip(err, row)))
                )
            options.append(candidates)

        hi, cost, grid = round_table(options, base, feasible)
        allocation[doc] = grid
        audit[doc] = [hi, cost]
    ws = shards(rng, "items", "doc r c hundredths weight", lines)
    ws["quotas.csv"] = table("doc index row_total col_total", quotas)
    ws[
        "adjust.md"
    ] = """逐单处理 6×6 的分配表，行列下标均为 0 至 5。每格原值为 hundredths / 100，只能取相邻向下或向上整数，原本整除的格必须原样保留。quotas 同时给出每行与每列必须达到的整数总额，两套都要精确满足。保证有解。
每格偏差为 |100 × 最终整数 − hundredths|。先最小化全表最大单格偏差，然后最小化全表偏差乘各自 weight 之和。仍相同按从上到下、从左到右展开的整数序列取字典序最小。"""
    return (
        "按 adjust.md 对 items 中的各单做双向取整。allocation 为 doc 到二维整数表（按行存储），audit 为 doc 到 [最大单格偏差,加权偏差总和] 的映射。",
        ws,
        {"allocation": allocation, "audit": audit},
    )


def choose_bids(menu, terms):
    def search(rest, tags, amounts, ids):
        if not rest:
            due = {}
            for k, v in amounts.items():
                fee, threshold, credit = terms[k]
                due[k] = fee + v - credit * int(v >= threshold)
            return sum(due.values()), len(due), sorted(ids), due
        pivot = rest & -rest
        best = None
        for bid, k, amount, group, mask in menu:
            if not (pivot & mask) or mask & rest != mask or group in tags:
                continue
            new = amounts.copy()
            new[k] = new.get(k, 0) + amount
            res = search(
                rest ^ mask,
                tags | ({group} if group != "-" else set()),
                new,
                ids + [bid],
            )
            if res and (not best or res[:3] < best[:3]):
                best = res
        return best

    return search((1 << 13) - 1, set(), {}, [])


def bundles(rng):
    bids = []
    pricing = []
    awards = {}
    charges = {}
    for j in range(12):
        lot = f"L{j:02}"
        vendors = list("ABCD")
        terms = {
            k: (rng.randint(20, 70), rng.randint(180, 370), rng.randint(40, 90))
            for k in vendors
        }
        pricing.extend([[lot, k, *t] for k, t in terms.items()])
        menu = []
        for i in range(44):
            parts = [i] if i < 13 else sorted(rng.sample(range(13), rng.randint(2, 5)))
            k = rng.choice(vendors)
            bid = f"Q{i:02}"
            amount = rng.randint(51, 99) * len(parts)
            group = "-" if i < 13 or i % 3 else rng.choice("xyz")
            mask = sum(1 << p for p in parts)
            menu.append((bid, k, amount, group, mask))
            bids.append([lot, bid, k, amount, group, "|".join(map(str, parts))])

        total, _, ids, due = choose_bids(menu, terms)
        awards[lot] = ids
        charges[lot] = [total, due]
    ws = shards(rng, "offers", "lot bid vendor cents group items", bids)
    ws["rates.csv"] = table("lot vendor fee threshold credit", pricing)
    ws[
        "rules.md"
    ] = """每个 lot 独立，必须将编号 0 至 12 的 13 件物品各买一次。每份 bid 报价内 items 用竖线分隔，必须整体接受或整体拒绝。group 相同的报价在一单中最多选一个，跨供应商也互斥，短横线表示不受限制。
按供应商合并选中的报价 cents，选中至少一份才加一次 fee。若该供应商所选报价的原始 cents 之和达到 threshold，再减一次 credit。全用整数分。
先让全单应付总额最低，再让有中标报价的供应商数最少，最后取按字典序升序排列的中标 bid 列表中字典序最小者。"""
    return (
        "按 rules.md 和 rates.csv 为 offers 中每单选择报价。awards 为 lot 到中标 bid 升序列表，charges 为 lot 到 [应付总额,中标供应商到其应付金额的对象]。",
        ws,
        {"awards": awards, "charges": charges},
    )
