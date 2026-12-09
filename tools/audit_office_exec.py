#!/usr/bin/env python3
"""审计用：自建办公题的独立解题脚本（不读标准答案），验证判分与题面一致。
覆盖全部 10 个自建办公族（invoices / logs / calendar / units / organize / dedupe / region / budget / config / minutes）；
有 office-self-* 题却没有对应解题函数时直接判失败（审计 G-24：此前 budget / config / minutes 三族不在内，没人发现）。
用法：python tools/audit_office_exec.py"""
import csv, glob, json, os, re, shutil, sys, tempfile
from collections import Counter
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

