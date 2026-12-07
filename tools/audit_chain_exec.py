#!/usr/bin/env python3
"""审计用：只看题面文字逐步执行长链路题，再用 grade.py 判分，验证“题面与标准答案一致”。
用法：python tools/audit_chain_exec.py"""
import glob, json, os, re, shutil, sys, tempfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "bench"))
import grade  # noqa: E402


def run(tdir):
    t = json.load(open(os.path.join(tdir, "task.json"), encoding="utf-8"))
    p = t["prompt"]
    d = tempfile.mkdtemp(prefix="dshb_chain_")
    try:
        shutil.rmtree(d)
        shutil.copytree(os.path.join(tdir, "workspace"), d)
        word = re.search(r"口令 (\w+)（", p).group(1)
        steps = re.findall(r"^(\d+)\. (.*)$", p, re.M)
        hist, created, report, prog = {}, {}, [], []
        cfg_p = os.path.join(d, "config.json")
        J = lambda: json.load(open(cfg_p, encoding="utf-8"))

        def W(c):
            open(cfg_p, "w", encoding="utf-8").write(json.dumps(c, indent=2) + "\n")

        for n, s in steps:
            n = int(n)
            before = J()
            if m := re.match(r"新建 notes/(\S+)，内容为一行：(.*)$", s):
                open(os.path.join(d, "notes", m[1]), "w", encoding="utf-8").write(m[2] + "\n")
                created[n] = m[1]
            elif m := re.match(r"新建 notes/(\S+)，内容是 notes/(\S+) 当前内容的全大写版本", s):
                txt = open(os.path.join(d, "notes", m[2]), encoding="utf-8").read().upper()
                open(os.path.join(d, "notes", m[1]), "w", encoding="utf-8").write(txt)
                created[n] = m[1]
            elif m := re.match(r"把 notes/(\S+) 重命名为 notes/(\S+)$", s):
                os.rename(os.path.join(d, "notes", m[1]), os.path.join(d, "notes", m[2]))
            elif m := re.match(r"删除 notes/(\S+)$", s):
                os.remove(os.path.join(d, "notes", m[1]))
            elif s.startswith("把 notes/ 下当前 .txt"):
                c = J()
                c["totals"]["notes"] = len([f for f in os.listdir(os.path.join(d, "notes")) if f.endswith(".txt")])
                W(c)
            elif m := re.match(r'把 config.json 顶层键 (\w+) 设为字符串 "(\w+)"', s):
                c = J(); c[m[1]] = m[2]; W(c)
            elif m := re.match(r"把 config.json 里 counters\.(\w) 加 (\d+)", s):
                c = J(); c["counters"][m[1]] += int(m[2]); W(c)
            elif m := re.match(r"在 table.csv 末尾追加一行：(.*)$", s):
                open(os.path.join(d, "table.csv"), "a", encoding="utf-8").write(m[1] + "\n")
            elif s.startswith("把 table.csv 中 qty"):
                c = J()
                c["totals"]["qty"] = sum(
                    int(l.split(",")[1]) for l in open(os.path.join(d, "table.csv"), encoding="utf-8").read().split("\n")[1:] if l
                )
                W(c)
            elif m := re.match(r"撤销第 (\d+) 步", s):
                j = int(m[1]); b, a = hist[j]; c = J()
                for k in set(b) | set(a):
                    if b.get(k) != a.get(k):
                        if k == "counters":
                            for x in "ab":
                                c["counters"][x] -= a["counters"][x] - b["counters"][x]
                        elif k in b:
                            c[k] = b[k]
                        else:
                            c.pop(k, None)
                W(c)
            elif m := re.match(r"把第 (\d+) 步新建的那个文件的文件名", s):
                report.append(created[int(m[1])])
            elif s.startswith("在 REPORT.md 追加一行 none"):
                report.append("none")
            elif s.startswith("清理"):
                for f in glob.glob(os.path.join(d, "notes", "*.tmp")):
                    os.remove(f)
            elif s.startswith("最后"):
                pass
            else:
                print("UNPARSED", s)
            hist[n] = (before, J())
            prog.append(f"step {n} done")
        open(os.path.join(d, "REPORT.md"), "w", encoding="utf-8").write("\n".join([word] + report) + "\n")
        open(os.path.join(d, "progress.log"), "w", encoding="utf-8").write("\n".join(prog) + "\n")
        return grade.grade(tdir, d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def main():
    bad = 0
    for t in sorted(glob.glob(os.path.join(ROOT, "tasks", "long-chain-*"))):
        r = run(t)
        print(os.path.basename(t), r["pass"], {k: v for k, v in r["detail"].items() if v is not True})
        if not r["pass"]:
            bad += 1
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

