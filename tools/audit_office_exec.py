#!/usr/bin/env python3
"""审计用：自建办公题的独立解题脚本（不读标准答案），验证判分与题面一致。
覆盖所有 office-self-* 自建办公题，包括多工作簿的独立求解。
有 office-self-* 题却没有对应解题函数时直接判失败（审计 G-24：此前 budget / config / minutes 三族不在内，没人发现）。
用法：python tools/audit_office_exec.py"""
import csv, glob, json, os, re, shutil, sys, tempfile
from collections import Counter, defaultdict
from pathlib import Path
from datetime import date, datetime

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "bench"))
import grade  # noqa: E402


def new(t):
    d = tempfile.mkdtemp(prefix="dshb_off_")
    shutil.rmtree(d)
    shutil.copytree(os.path.join(t, "workspace"), d)
    return d


def wcsv(p, rows):
    with open(p, "w", encoding="utf-8", newline="") as f:
        csv.writer(f, lineterminator="\n").writerows(rows)


M = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}


def s_invoices(d):
    out = []
    for f in sorted(glob.glob(os.path.join(d, "invoices", "*.txt"))):
        t = open(f, encoding="utf-8").read()
        no = re.search(r"(FP\d{8})", t)[1]
        if m := re.search(r"(\d{4})年(\d+)月(\d+)日", t):
            dt = date(int(m[1]), int(m[2]), int(m[3]))
        elif m := re.search(r"Date: (\d+) (\w{3}) (\d{4})", t):
            dt = date(int(m[3]), M[m[2]], int(m[1]))
        elif m := re.search(r"(\d{4})/(\d{2})/(\d{2})", t):
            dt = date(*map(int, m.groups()))
        else:
            m = re.search(r"(\d{4})-(\d{2})-(\d{2})", t)
            dt = date(*map(int, m.groups()))
        m = re.search(r"(?:价税合计（小写）：¥|Total: |RMB |总计：)([\d,]+\.\d+)", t)
        tot = float(m[1].replace(",", ""))
        out.append([no, dt.isoformat(), f"{tot:.2f}"])
    out.sort(key=lambda r: (r[1], r[0]))
    wcsv(os.path.join(d, "invoices.csv"), [["invoice_no", "date", "total"]] + out)


def s_logs(d):
    ips, hrs, s5, paths = Counter(), Counter(), 0, set()
    for l in open(os.path.join(d, "access.log"), encoding="utf-8"):
        m = re.match(r'(\S+) - - \[\d+/\w+/\d+:(\d\d):.*?"GET (\S+) HTTP/1.1" (\d+)', l)
        ips[m[1]] += 1; hrs[m[2]] += 1; s5 += int(m[4]) >= 500; paths.add(m[3].split("?")[0])
    top = sorted(ips, key=lambda k: (-ips[k], k))[:3]
    bh = sorted(hrs, key=lambda h: (-hrs[h], h))[0]
    json.dump({"top_ips": top, "status_5xx": s5, "busiest_hour": bh, "unique_paths": len(paths)},
              open(os.path.join(d, "answers.json"), "w", encoding="utf-8"))


def s_calendar(d):
    ev, cur = [], {}
    for l in open(os.path.join(d, "events.ics"), encoding="utf-8").read().splitlines():
        if ":" in l:
            k, v = l.split(":", 1); cur[k] = v
        if l == "END:VEVENT":
            ev.append((cur["UID"], datetime.strptime(cur["DTSTART"], "%Y%m%dT%H%M%S"),
                       datetime.strptime(cur["DTEND"], "%Y%m%dT%H%M%S")))
    pr = sorted(f"{min(a[0], b[0])},{max(a[0], b[0])}" for i, a in enumerate(ev) for b in ev[i + 1:]
                if a[1] < b[2] and b[1] < a[2])
    open(os.path.join(d, "conflicts.txt"), "w", encoding="utf-8").write("\n".join(pr) + "\n")


def s_units(d):
    rows = []
    for l in open(os.path.join(d, "products.md"), encoding="utf-8"):
        c = [x.strip() for x in l.strip().strip("|").split("|")]
        if not c[0].startswith("SKU-"):
            continue
        m = re.match(r"([\d.]+)(kg|g|斤|lb)", c[2])
        v = float(m[1])
        kg = {"g": v / 1000, "kg": v, "斤": v / 2, "lb": v * 0.45359237}[m[2]]
        rows.append([c[0], kg, float(c[3]) / kg])
    rows.sort(key=lambda r: r[2])
    wcsv(os.path.join(d, "products.csv"),
         [["sku", "weight_kg", "price_per_kg"]] + [[s, f"{k:.3f}", f"{p:.2f}"] for s, k, p in rows])


def s_organize(d):
    inbox = os.path.join(d, "inbox")
    for f in os.listdir(inbox):
        ym = None
        if m := re.search(r"(\d{4})(\d{2})\d{2}", f):
            ym = f"{m[1]}-{m[2]}"
        if m := re.search(r"(\d{4})[-.](\d{2})[-.]\d{2}", f):
            ym = f"{m[1]}-{m[2]}"
        if m := re.match(r"\d{2}-(\d{2})-(\d{4})_", f):
            ym = f"{m[2]}-{m[1]}"
        if ym:
            os.makedirs(os.path.join(inbox, ym), exist_ok=True)
            shutil.move(os.path.join(inbox, f), os.path.join(inbox, ym, f))


def s_dedupe(d):
    seen, out = set(), []
    for r in csv.DictReader(open(os.path.join(d, "contacts.csv"), encoding="utf-8")):
        e = r["email"].strip().lower()
        if e in seen:
            continue
        seen.add(e)
        out.append([r["name"], e, re.sub(r"\D", "", r["phone"].replace("+86", ""))])
    wcsv(os.path.join(d, "contacts_clean.csv"), [["name", "email", "phone"]] + out)


def s_region(d):
    reg = {r["customer_id"]: r["region"] for r in csv.DictReader(open(os.path.join(d, "customers.csv"), encoding="utf-8"))}
    agg = {}
    for r in csv.DictReader(open(os.path.join(d, "orders.csv"), encoding="utf-8")):
        if "2026-04-01" <= r["date"] <= "2026-06-30":
            a = agg.setdefault(reg[r["customer_id"]], [0, 0.0])
            a[0] += 1; a[1] += float(r["amount"])
    rows = sorted(([k, v[0], f"{v[1]:.2f}"] for k, v in agg.items()), key=lambda x: -float(x[2]))
    wcsv(os.path.join(d, "region_summary.csv"), [["region", "order_count", "total_amount"]] + rows)


def s_budget(d):
    import openpyxl
    tot = {}
    for r in csv.DictReader(open(os.path.join(d, "expenses.csv"), encoding="utf-8")):
        m = int(r["date"][5:7])
        key = (r["category"].strip(), m)
        tot[key] = tot.get(key, 0) + round(float(r["amount"]) * 100)  # 分为单位累加，避免浮点误差
    cats = sorted({c for c, _ in tot})
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["类别"] + [f"{m}月" for m in range(1, 7)] + ["合计"])
    for c in cats:
        row = [tot.get((c, m), 0) for m in range(1, 7)]
        ws.append([c] + [v / 100 for v in row] + [sum(row) / 100])
    col = [sum(tot.get((c, m), 0) for c in cats) for m in range(1, 7)]
    ws.append(["合计"] + [v / 100 for v in col] + [sum(col) / 100])
    wb.save(os.path.join(d, "budget.xlsx"))


def s_config(d):
    mail = open(os.path.join(d, "email.txt"), encoding="utf-8").read()
    port = re.search(r"端口改成\s*(\d+)", mail)[1]
    ttl = re.search(r"ttl\s*=\s*(\d+)", mail)[1]
    backend = re.search(r"backend\s*=\s*(\w+)", mail)[1]
    out, sec = [], None
    for line in open(os.path.join(d, "settings.ini"), encoding="utf-8").read().splitlines():
        m = re.match(r"\s*\[(\w+)\]", line)
        if m:
            sec = m[1]
            out.append(line)
            continue
        kv = re.match(r"\s*(\w+)\s*=\s*(.*)$", line)
        if kv:
            k, v = kv[1], kv[2].strip()
            if sec == "server" and k == "port":
                line = f"port = {port}"
            elif sec == "server" and k == "debug":
                line = "debug = false"
            elif sec == "database" and k == "legacy_mode":
                continue
            elif sec == "database" and k == "pool_size":
                line = f"pool_size = {int(v) * 2}"
            elif sec == "mail" and k == "sender":
                line = f"from_addr = {v}"
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    out += ["", "[cache]", f"backend = {backend}", f"ttl = {ttl}"]
    open(os.path.join(d, "settings.ini"), "w", encoding="utf-8").write("\n".join(out) + "\n")


def s_minutes(d):
    todo = []
    for raw in open(os.path.join(d, "minutes.md"), encoding="utf-8"):
        line = raw.strip().lstrip("-").strip()
        if "已完成" in line or line.startswith("讨论"):
            continue
        if m := re.match(r"ACTION:\s*(\S+)\s*-\s*(.+?)\s*\(due (\d{4}-\d{2}-\d{2})\)", line):
            todo.append({"owner": m[1], "task": m[2], "due": m[3]})
        elif m := re.match(r"@(\S+) 负责在 (\d+)月(\d+)日 前(.+?)。", line):
            todo.append({"owner": m[1], "task": m[4], "due": f"2026-{int(m[2]):02d}-{int(m[3]):02d}"})
        elif m := re.match(r"(\S+) 答应 (\d{4})/(\d{2})/(\d{2}) 之前(.+?)。", line):
            todo.append({"owner": m[1], "task": m[5], "due": f"{m[2]}-{m[3]}-{m[4]}"})
        elif m := re.match(r"待办：(.+?)，责任人 (\S+)，截止 (\d{2})-(\d{2})", line):
            todo.append({"owner": m[2], "task": m[1], "due": f"2026-{m[3]}-{m[4]}"})
    json.dump(todo, open(os.path.join(d, "todo.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def _workbook_csv(ws, pattern):
    for file in sorted(ws.glob(pattern)):
        with file.open(encoding="utf-8-sig", newline="") as f:
            it = csv.reader(f)
            next(it)
            yield from it


def s_rebates(d):
    import openpyxl

    ws = Path(d)
    wb = openpyxl.load_workbook(ws / "imports.xlsx", data_only=True)
    sales = [row for tab in wb for row in list(tab.values)[1:]]
    caps = {
        shop: tuple(map(int, a)) for shop, *a in _workbook_csv(ws, "rules/terms.csv")
    }

    def calc(day):
        seen = set()
        store = Counter()
        for ident, _, post, k, sale_day, v, status in sorted(sales, key=lambda r: -r[1]):
            if post > day or ident in seen:
                continue
            seen.add(ident)
            if status != "void":
                store[k, sale_day // 30] += v
        result = {}
        for k, (cap, t, b) in caps.items():
            amounts = []
            for q in (0, 3):
                prev = 0
                for m in range(q, q + 3):
                    x = sum(store[k, i] for i in range(q, m + 1))
                    val = 3 * min(x, t * 100) + (3 + b) * max(0, x - t * 100)
                    current = min(cap, val // 100 + int(val % 100 >= 50))
                    amounts.append(current - prev)
                    prev = current
            result[k] = amounts
        return result

    old, new = calc(160), calc(220)
    _write_workbook(
        ws,
        {
            "核定": new,
            "差额": {k: [x - y for x, y in zip(v, old[k])] for k, v in new.items()},
        },
    )


def s_roster(d):
    import openpyxl

    ws = Path(d)
    jobs = defaultdict(list)
    for ident, worker, team, a, b, p in list(
        openpyxl.load_workbook(ws / "shifts.xlsx").active.values
    )[1:]:
        jobs[worker].append((p, ident, team, a, b))
    breaks = defaultdict(list)
    for who, a, b in _workbook_csv(ws, "rests/*.csv"):
        breaks[who].append(range(int(a), int(b)))
    workers = [
        row[0]
        for row in list(openpyxl.load_workbook(ws / "input.xlsx").active.values)[1:]
    ]
    result = {k: {w: [0] * 4 for w in workers} for k in ["常规", "加时"]}
    for w in workers:
        week = 112
        for day in range(7):
            left = min(24, week)
            for t in range(day * 96, day * 96 + 96):
                if any(t in interval for interval in breaks[w]):
                    continue
                team = min((j for j in jobs[w] if j[3] <= t < j[4]), default=None)
                if team is None:
                    continue
                result["常规" if left else "加时"][w]["ABCD".index(team[2])] += 15
                if left:
                    week -= 1
                    left -= 1
    _write_workbook(ws, result)


def s_staffing(d):
    from itertools import permutations
    import openpyxl

    ws = Path(d)
    team = "ABCDE"
    rates = defaultdict(dict)
    vbook = openpyxl.load_workbook(ws / "visits.xlsx")
    for tab in vbook:
        for area, turn, member, stop, price in list(tab.values)[1:]:
            rates[area][int(turn) - 1, team.index(member), int(stop) - 1] = int(price)

    flips = defaultdict(lambda: defaultdict(set))
    for area, wave, turn, member, stop in _workbook_csv(ws, "changes/*.csv"):
        key = (int(turn) - 1, team.index(member), int(stop) - 1)
        flips[area][int(wave)].symmetric_difference_update({key})

    wb = openpyxl.load_workbook(ws / "input.xlsx")
    areas = [row[0].value for row in list(wb["开班"].rows)[1:]]
    all_perms = list(permutations(range(5)))

    def solve_area(cost, banned, lock_first=None):
        # Independent iterative layer-by-layer enumeration by team assignment across 5 rounds.
        allowed = [
            [
                p for p in all_perms
                if all((r, i, x) not in banned for i, x in enumerate(p))
                and (lock_first is None or r > 0 or p == lock_first[0])
            ]
            for r in range(5)
        ]
        best = None
        winners = []

        def dfs(r, used_mask, prev_p, bill, chg, seq):
            nonlocal best, winners
            if lock_first is not None and best is not None and chg > best[0]:
                return
            if r == 5:
                key = (chg, max(bill), sum(bill))
                if best is None or key < best:
                    best = key
                    winners = [seq]
                elif key == best:
                    winners.append(seq)
                return
            for p in allowed[r]:
                bad = False
                nxt_mask = list(used_mask)
                nxt_bill = list(bill)
                for i, x in enumerate(p):
                    bit = 1 << x
                    if nxt_mask[i] & bit:
                        bad = True
                        break
                    nxt_mask[i] |= bit
                    nxt_bill[i] += cost[r, i, x] + (2 * abs(x - prev_p[i]) if r else 0)
                if bad:
                    continue
                add_chg = sum(a != b for a, b in zip(p, lock_first[r])) if lock_first is not None else 0
                dfs(r + 1, nxt_mask, p, nxt_bill, chg + add_chg, seq + [p])

        dfs(0, [0] * 5, None, [0] * 5, 0, [])
        chosen = min(winners)
        fixed = sum(
            all(w[r][i] == chosen[r][i] for w in winners)
            for r in range(5) for i in range(5)
        )
        return chosen, best, len(winners), fixed

    open_rows = {}
    rev_rows = {}
    audit_rows = {}
    for area in areas:
        b1 = set(flips[area][1])
        first, r1, n1, _ = solve_area(rates[area], b1, None)
        b2 = b1 ^ flips[area][2]
        second, r2, n2, fix2 = solve_area(rates[area], b2, first)
        open_rows[area] = [x + 1 for p in first for x in p]
        rev_rows[area] = [x + 1 for p in second for x in p]
        audit_rows[area] = [r1[1], r1[2], n1, r2[0], r2[1], r2[2], n2, fix2]

    tables = {"开班": open_rows, "改派": rev_rows, "核算": audit_rows}
    for tab in wb:
        for row in list(tab.rows)[1:]:
            vals = tables[tab.title][row[0].value]
            for cell, x in zip(row[1:], vals):
                cell.value = x
    wb.save(ws / "output.xlsx")


def s_pooling(d):
    """Independently solve for each payer's unpaid fraction, checking every fixed point exactly."""
    from fractions import Fraction
    from itertools import product

    import openpyxl

    ws = Path(d)
    source = openpyxl.load_workbook(ws / "本期.xlsx", data_only=True).active
    items = {(p, i): (b, g, row) for p, i, b, g, *row in list(source.values)[1:]}
    dest = openpyxl.load_workbook(ws / "input.xlsx")
    names = "ABCDEFGH"
    ix = range(len(names))
    ledger = {"方案": {}, "逐组": {}}

    def ratios(due, opening):
        # The all-paid inflow minus the actual inflow is the sum of
        # counterparties' unpaid fractions times their obligations.
        nominal = list(map(sum, due))
        gap = [nominal[i] - opening[i] - sum(r[i] for r in due) for i in ix]
        # Estimate the active set only. Certify it exactly below, with exhaustive fallback.
        loss = [0.] * len(names)
        for _ in range(80):
            loss = [max(0., (gap[i] + sum(loss[j] * due[j][i] for j in ix))/nominal[i]) for i in ix]
        def solve(short):
            a = [[nominal[j] if i == j else -due[j][i] for j in short] + [gap[i]] for i in short]
            for k, row in enumerate(a):
                for other in a[k+1:]:
                    other[:] = [x * row[k] - y * other[k] for x, y in zip(other, row)]
            x = [Fraction(0)] * len(names)
            for k in reversed(range(len(a))):
                x[short[k]] = (Fraction(a[k][-1]) - sum(c*x[j] for j,c in zip(short,a[k])))/a[k][k]
            if all(0 <= x[i] <= 1 and nominal[i]*x[i] == max(0, gap[i]+sum(
                    x[j]*due[j][i] for j in ix)) for i in ix):
                return [1-v for v in x]

        found = solve([i for i in ix if loss[i] > 1e-10])
        if found is not None:
            return found
        for flag in product([0, 1], repeat=len(names)):
            found = solve([i for i in ix if flag[i]])
            if found is not None:
                return found
        raise ValueError("no consistent clearing vector")

    arrears = {}
    for period in sorted({key[0] for key in items}):
        area = period.split("-")[0]
        opening, pack, new = zip(*(items[period, i] for i in names))
        due = [[v + arrears.get((area, i, j), 0) for j, v in enumerate(row)]
               for i, row in enumerate(new)]
        candidates = []
        for mask in product([0, 1], repeat=len(names)):
            spent = sum(pack[i]*mask[i] for i in ix)
            if sum(mask) > 3 or spent > 66:
                continue
            paid = ratios(due, [opening[i]+pack[i]*mask[i] for i in ix])
            external = sum(paid[i]*due[i][-1] for i in ix)
            winners = "".join(names[i] for i in ix if mask[i])
            candidates.append((-sum(p == 1 for p in paid), -external, spent, winners, paid))
        count, neg, used, chosen, paid = min(candidates)
        ties = sum(row[:3] == (count, neg, used) for row in candidates)
        settled = 0
        for i, payer in enumerate(names):
            amounts = [v*paid[i] for v in due[i]]
            booked = [int(x) for x in amounts]
            left = int(sum(amounts)) - sum(booked)
            for j in sorted(range(9),key=lambda j: (amounts[j] % 1, -j), reverse=True)[:left]:
                booked[j] += 1
            settled += booked[-1]
            for j, v in enumerate(booked):
                arrears[area, i, j] = due[i][j] - v
            total = sum(due[i])
            ledger["逐组"][period+payer] = [int(payer in chosen), total, int(paid[i] == 1),
                                           sum(booked), total-sum(booked), *booked]
        ledger["方案"][period] = [chosen or "-", -count, f"n{-neg.numerator}",
                                  f"d{neg.denominator}", used, ties, settled]
    for tab in dest:
        for row in list(tab.rows)[1:]:
            for cell, val in zip(row[1:], ledger[tab.title][row[0].value]):
                cell.value = val
    dest.save(ws / "output.xlsx")


def s_repertory(workspace):
    """Find a common floor, then maximize weighted receipts under that floor."""
    from itertools import permutations
    import openpyxl

    ws = Path(workspace)
    inputs = openpyxl.load_workbook(ws / "档期.xlsx")
    result = openpyxl.load_workbook(ws / "input.xlsx")

    def rows(ws):
        return list(ws.values)[1:]

    alphabet = "ABCDEFG"
    sales = {(a, b, c): dict(zip(alphabet, x)) for a, b, c, *x in rows(inputs["票房"])}
    costs = {(a, b): dict(zip(alphabet, x)) for a, b, *x in rows(inputs["换景费"])}
    fees = {(a, b): (c, x) for a, b, c, *x in rows(inputs["赞助"])}
    for team_row in list(result["排期"].rows)[1:]:
        team = team_row[0].value
        full = defaultdict(lambda: defaultdict(list))

        def payoff(word, branch):
            path = ["S", "S", branch[0], branch[0], branch, branch, branch]
            base = sum(
                sales[team, node, i][code]
                for i, (node, code) in enumerate(zip(path, word), 1)
            )
            base -= sum(costs[team, x][y] for x, y in zip(word, word[1:]))
            a, b, c, d, e, f, g = [word.index(z) + 1 for z in fees[team, branch][1]]
            if a < b and abs(b - c) > 1:
                base -= 3
            if (d <= 2) + (e > 4) == 1 and g > f:
                base += 4
            if min(a, e) < c < max(a, e) and abs(b - g) % 2 == 0:
                base += 2
            if {a, d} in ({5, 6}, {6, 7}):
                base -= 5
            return base

        cases = ("LX", "LY", "RX", "RY")
        for perm in permutations(alphabet):
            word = "".join(perm)
            for leaf in cases:
                full[word[:4]][leaf].append((payoff(word, leaf), word[4:]))

        def schedule(ban=None):
            # Collect continuation options sorted by shared first two nights.
            candidates = defaultdict(lambda: defaultdict(list))
            for prefix, tails in full.items():
                for branch in ("L", "R"):
                    option = []
                    for letter in ("X", "Y"):
                        leaf = branch + letter
                        valid = tails[leaf]
                        if ban and (ban[0] == "S" or leaf.startswith(ban[0])):
                            valid = [
                                (s, t)
                                for s, t in valid
                                if (prefix + t)[ban[1] - 1] != ban[2]
                            ]
                        if not valid:
                            break
                        highest = max(s for s, t in valid)
                        tied = [t for s, t in valid if s == highest]
                        option.append(
                            (
                                highest,
                                min(tied),
                                len(tied),
                                highest * fees[team, leaf][0],
                            )
                        )
                    if len(option) < 2:
                        continue
                    x, y = option
                    candidates[prefix[:2]][branch].append(
                        (
                            min(x[0], y[0]),
                            x[-1] + y[-1],
                            x[2] * y[2],
                            prefix[2:] + x[1] + y[1],
                        )
                    )
            bound = max(
                min(max(v[0] for v in pair[b]) for b in "LR")
                for pair in candidates.values()
                if len(pair) == 2 and all(pair.values())
            )
            finalists = []
            for head, pair in candidates.items():
                items = []
                for branch in "LR":
                    ok = [z for z in pair[branch] if z[0] >= bound]
                    if not ok:
                        break
                    maximum = max(z[1] for z in ok)
                    top = [z for z in ok if z[1] == maximum]
                    items.append(
                        (maximum, sum(z[2] for z in top), min(z[3] for z in top))
                    )
                if len(items) < 2:
                    continue
                (left, lc, x), (right, rc, y) = items
                finalists.append(
                    (left + right, lc * rc, head + x[:2] + y[:2] + x[2:] + y[2:])
                )
            value = max(z[0] for z in finalists)
            winners = [z for z in finalists if z[0] == value]
            return [
                bound,
                value,
                sum(z[1] for z in winners),
                min(z[2] for z in winners),
            ]

        actual = schedule()
        rep = actual[-1]
        for j, leaf in enumerate(cases):
            start = 2 + 2 * (j // 2)
            i = 6 + 3 * j
            actual.append(
                payoff(rep[:2] + rep[start : start + 2] + rep[i : i + 3], leaf)
            )
        for cell, value in zip(team_row[1:], actual):
            cell.value = value
        for swap_row in list(result["换剧"].rows)[1:]:
            label = swap_row[0].value
            name, node, night = label.split("-")
            if name != team:
                continue
            night = int(night)
            offset = {"S": 0, "L": 0, "R": 2, "LX": 2, "LY": 5, "RX": 8, "RY": 11}[node]
            letter = rep[night - 1 + offset]
            alt = schedule((node, night, letter))
            output = [letter, *alt, sum(x != y for x, y in zip(rep, alt[-1]))]
            for cell, value in zip(swap_row[1:], output):
                cell.value = value
    result.save(ws / "output.xlsx")


def _write_workbook(ws, expected):
    import openpyxl

    wb = openpyxl.load_workbook(ws / "input.xlsx")
    for tab in wb:
        for row in list(tab.rows)[1:]:
            values = expected[tab.title][row[0].value]
            assert len(row) == len(values) + 2
            for cell, x in zip(row[1:], values + [sum(values)]):
                cell.value = x
    wb.save(ws / "output.xlsx")


def main():
    bad = 0
    for t in sorted(glob.glob(os.path.join(ROOT, "tasks", "office-self-*"))):
        k = os.path.basename(t).split("-")[2]
        fn = globals().get("s_" + k)
        if not fn:
            print(os.path.basename(t), "缺少独立解题函数 s_" + k)
            bad += 1
            continue
        d = new(t)
        try:
            fn(d)
            r = grade.grade(t, d)
            print(os.path.basename(t), r["pass"], "" if r["pass"] else str(r["detail"])[:200])
            if not r["pass"]:
                bad += 1
        finally:
            shutil.rmtree(d, ignore_errors=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

