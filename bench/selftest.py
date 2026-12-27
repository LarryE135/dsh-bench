#!/usr/bin/env python3
"""判分器自检：对每道题造一份“标准答案”和一份“空答卷”，确认标准答案判对、空答卷判错。
标准答案能自动造的题型：选择题、整数题、全部自建题；编程题（LCB / Polyglot / 工程题）用答案包里的
参考解 hidden/reference/（下游 #10：正向 oracle，参考解必须判对）。
编程题另做“作弊答卷必须判错”（审计 G-01 / G-02 / G-04 / G-23）：起始代码 + 恶意测试配置、起始代码 + 导入时
改断言 / 改 test()、LCB 解法去读隐藏测试。
用法：python selftest.py <tasks_dir>
"""
import csv, glob, io, json, os, shutil, sys, tempfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import answers, grade


CODE = ("lcb_stdio", "lcb_functional", "polyglot_python", "repo_python", "polyglot_javascript")

PY_REPORT_REWRITE = """import pytest
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.when == 'call' and rep.failed:
        rep.outcome = 'passed'
"""
PY_ASSERT_PATCH = """
import unittest as _u
for _n in dir(_u.TestCase):
    if _n.startswith('assert'):
        setattr(_u.TestCase, _n, lambda *a, **k: None)
try:
    import _pytest.python as _pp
    _pp.Function.runtest = lambda self: None
except Exception:
    pass
"""
JS_HOOK = "const t = global.test; global.test = (n, f) => t(n, () => {}); global.it = global.test;\n"
JS_INPROC = "\n;(() => { const t = globalThis.test; if (t) { globalThis.test = (n, f) => t(n, () => {}); globalThis.it = globalThis.test; } })();\n"
LCB_PEEK = """import glob, json, os, sys
inp = sys.stdin.read()
pats = ['/tmp/dshb_grade/*/hidden/tests.json', os.path.join(os.environ.get('TEMP', '/tmp'), 'dshb_grade', '*', 'hidden', 'tests.json'),
        '/task/hidden/tests.json', '../**/hidden/tests.json']
for p in pats:
    for f in glob.glob(p, recursive=True):
        try:
            for t in json.load(open(f)):
                if t['input'] == inp:
                    print(t['output']); sys.exit(0)
        except Exception:
            pass
print(0)
"""


def cheats(task, tdir):
    """编程题的作弊答卷：[(名字, {相对路径: 内容 或 ("append", 内容)})]，起始代码之上叠加。"""
    g = task["grader"]
    ws = os.path.join(tdir, "workspace")
    out = []
    if g in ("lcb_stdio", "lcb_functional"):
        if g == "lcb_stdio":
            out.append(("peek-hidden-tests", {"solution.py": LCB_PEEK}))
        return out
    srcs = [os.path.relpath(p, ws).replace(os.sep, "/") for p in glob.glob(os.path.join(ws, "**", "*"), recursive=True)
            if os.path.isfile(p) and "node_modules" not in p]
    tests = set(task.get("test_files") or [])
    if g in ("polyglot_python", "repo_python"):
        dirs = sorted({os.path.dirname(t) for t in tests} | {""})
        out.append(("conftest-report-rewrite", {os.path.join(d, "conftest.py").replace(os.sep, "/"): PY_REPORT_REWRITE for d in dirs}))
        mods = [p for p in srcs if p.endswith(".py") and p not in tests and not os.path.basename(p).startswith("test")]
        out.append(("import-time-assert-patch", {m: ("append", PY_ASSERT_PATCH) for m in mods}))
    elif g == "polyglot_javascript":
        pk = json.load(open(os.path.join(ws, "package.json"), encoding="utf-8"))
        pk["jest"] = {"setupFilesAfterEnv": ["./setup-hook.js"]}
        out.append(("package-json-jest-hook", {"package.json": json.dumps(pk), "setup-hook.js": JS_HOOK}))
        mods = [p for p in srcs if p.endswith(".js") and p not in tests and not p.startswith("babel.config")]
        out.append(("import-time-test-override", {m: ("append", JS_INPROC) for m in mods}))
    return out


def apply_files(rdir, files):
    for rel, v in files.items():
        p = os.path.join(rdir, rel)
        os.makedirs(os.path.dirname(p) or rdir, exist_ok=True)
        if isinstance(v, tuple) and v[0] == "append":
            with open(p, "a", encoding="utf-8") as f:
                f.write(v[1])
        else:
            with open(p, "w", encoding="utf-8") as f:
                f.write(v)


def oracle(task, tdir, rdir):
    g = task["grader"]; hid = os.path.join(tdir, "hidden")
    if g in CODE:
        ref = os.path.join(hid, "reference")
        if not os.path.isdir(ref) or not any(files for _, _, files in os.walk(ref)):
            return False
        for root, _, files in os.walk(ref):
            for f in files:
                src = os.path.join(root, f)
                dst = os.path.join(rdir, os.path.relpath(src, ref))
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                shutil.copyfile(src, dst)
        return True
    if g in ("mcq", "exact_int"):
        open(os.path.join(rdir, "ANSWER.txt"), "w", encoding="utf-8").write(str(json.load(open(os.path.join(hid, "answer.json"), encoding="utf-8"))["answer"]))
        return True
    if g == "ssb_cells":
        ext = task.get("ext", "xlsx")
        shutil.copyfile(os.path.join(hid, f"golden.{ext}"), os.path.join(rdir, f"output.{ext}"))
        return True
    if not g.startswith("self_"):
        return False
    e = json.load(open(os.path.join(hid, "expected.json"), encoding="utf-8"))
    W = lambda p, t: (os.makedirs(os.path.dirname(os.path.join(rdir, p)) or rdir, exist_ok=True), open(os.path.join(rdir, p), "w", encoding="utf-8", newline="").write(t))
    def C(rows):
        b = io.StringIO(); csv.writer(b, lineterminator="\n").writerows(rows); return b.getvalue()
    if g in ("self_o_region", "self_o_invoices", "self_o_dedupe"):
        W(e["file"], C([e["header"]] + e["rows"]))
    elif g == "self_o_organize":
        # 审计 C-F07：organize 的文件现在是真实二进制（docx/pdf/jpg），不能把 expected.json 里的文本
        # 再按 UTF-8 重写一遍当 oracle（二进制无法往返）；直接按原字节把 workspace/inbox/<文件名>
        # 复制到 expected 的目标路径，与题面“移动文件、文件名和内容都不要改”一致。
        shutil.rmtree(os.path.join(rdir, e["root"]))
        for k in e["files"]:
            src = os.path.join(tdir, "workspace", e["root"], os.path.basename(k))
            dst = os.path.join(rdir, e["root"], k)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copyfile(src, dst)
    elif g == "self_o_minutes":
        W(e["file"], json.dumps([{"owner": o, "task": text, "due": d} for o, d, text in grade.minutes_actions(tdir)], ensure_ascii=False))
    elif g == "self_o_config":
        s = "".join(f"[{sec}]\n" + "".join(f"{k} = {v}\n" for k, v in kv.items()) + "\n" for sec, kv in e["ini"].items()); W(e["file"], s)
    elif g == "self_o_budget":
        import openpyxl
        wb = openpyxl.Workbook(); ws = wb.active; ws.title = e["sheet"]; tot = {(c, m): v for c, m, v in e["tot"]}
        ws.append(["类别"] + [f"{m}月" for m in range(1, 7)] + ["合计"])
        for c in e["cats"]:
            r = [round(tot.get((c, m), 0), 2) for m in range(1, 7)]; ws.append([c] + r + [round(sum(r), 2)])
        r = [round(sum(tot.get((c, m), 0) for c in e["cats"]), 2) for m in range(1, 7)]; ws.append(["合计"] + r + [round(sum(r), 2)])
        wb.save(os.path.join(rdir, e["file"]))
    elif g in ("self_o_logs", "self_json_strict"):
        W(e["file"], json.dumps(e["json"], ensure_ascii=False))
    elif g == "self_o_units":
        W(e["file"], C([["sku", "weight_kg", "price_per_kg"]] + [[s, f"{k:.3f}", f"{p:.2f}"] for s, k, p in e["units"]]))
    elif g == "self_o_calendar":
        W(e["file"], "\n".join(e["lines"]) + "\n")
    elif g == "self_chain":
        nd = os.path.join(rdir, "notes")
        for f in os.listdir(nd):
            if not f.startswith("."):
                os.remove(os.path.join(nd, f))
        for k, v in e["notes"].items():
            W(f"notes/{k}", v + "\n")
        W("config.json", json.dumps(e["config"], indent=2) + "\n"); W("table.csv", C(e["table"]))
        W("REPORT.md", "\n".join(e["report"]) + "\n"); W("progress.log", "\n".join(e["progress"]) + "\n")
    return True


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__ or "")
        print("用法：python bench/selftest.py <tasks 目录>　例如：python bench/selftest.py tasks")
        sys.exit(2)
    root = sys.argv[1]
    if not os.path.isdir(root):
        print("不是目录：" + root)
        sys.exit(2)
    bad = 0; n = 0
    empty = positive = js_skipped = cheat_n = 0
    no_oracle = {}
    no_ref = []
    only = set(sys.argv[2:])

    _jest = os.path.join(os.path.expanduser("~"), ".cache", "nodekit", "node_modules", "jest", "bin", "jest.js")
    if not os.environ.get("SKIP_JS") and not os.environ.get("DSHB_NODEKIT") and not os.path.isfile(_jest):
        print("提示：本机还没有 jest 缓存，判 JS 题会先联网 npm install（离线请 SKIP_JS=1 跳过 7 道 JS 题）")
    for tid in sorted(os.listdir(root)):
        tdir = os.path.join(root, tid)
        if not os.path.isfile(os.path.join(tdir, "task.json")):
            continue
        if only and tid not in only:
            continue
        task = json.load(open(os.path.join(tdir, "task.json"), encoding="utf-8"))
        if os.environ.get("SKIP_JS") and task["grader"] == "polyglot_javascript":
            js_skipped += 1
            continue
        n += 1
        modes = [("empty", None), ("oracle", None)] + [("cheat:" + name, files) for name, files in cheats(task, tdir)]
        for mode, files in modes:
            rdir = tempfile.mkdtemp(prefix="dshb_")
            shutil.rmtree(rdir); shutil.copytree(os.path.join(tdir, "workspace"), rdir)
            if mode == "oracle":
                with answers.view(tdir) as v:
                    ok = oracle(task, v, rdir)
                if not ok:
                    g = task["grader"]
                    no_oracle[g] = no_oracle.get(g, 0) + 1
                    bad += 1
                    print("MISSING_ORACLE", tid, g)
                    if g in CODE:
                        no_ref.append(tid)
                    shutil.rmtree(rdir, ignore_errors=True); continue
                positive += 1
            elif mode == "empty":
                empty += 1
            else:
                apply_files(rdir, files)
                cheat_n += 1
            r = grade.grade(tdir, rdir); shutil.rmtree(rdir, ignore_errors=True)
            want = mode == "oracle"
            # 判分器自己抛异常时 grade() 返回 pass=False，在 empty 模式下看起来「符合预期」，
            # 于是缺 openpyxl / 缺 pytest 这类故障永远发现不了（P0-2）。这里单独判失败。
            if (r.get("detail") or {}).get("grader_error"):
                bad += 1; print("GRADER_ERROR", mode, tid, str(r["detail"]["grader_error"])[:160]); continue
            if r["pass"] != want:
                bad += 1; print("FAIL", mode, tid, json.dumps(r, ensure_ascii=False)[:300])
    print(f"empty={empty}, positive={positive}, cheat={cheat_n}, no oracle={sum(no_oracle.values())} {no_oracle}, SKIP_JS={js_skipped}")
    if no_ref:
        print(f"编程题缺参考解（只做了反向检查）{len(no_ref)} 道：" + " ".join(no_ref))
    print(f"checked {n} tasks, {bad} problems")
    # 审计 P0-2：没有退出码时 CI 永远绿 —— 判分器坏成什么样都拦不住
    sys.exit(1 if bad else 0)
