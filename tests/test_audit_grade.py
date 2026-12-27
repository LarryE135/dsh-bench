"""审计「判分与题库」剩余问题回归（G-04 至 G-24、下游 #1 / #3 / #10 / #13）。

每条都按「撤掉修复就失败」来写：要么直接复现审计里的错误答卷 / 错误输入，要么断言修复引入的行为
（哨兵、内存里的隐藏测试、两级泄漏词表……）。JS 端到端用例需要 node 与 jest，缺了跳过
（CI 的 selftest-js 任务里有 jest）。只在 POSIX 上能做的（假 docker、假 soffice 可执行脚本）在 Windows 跳过。
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import textwrap

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
TOOLS = ROOT / "tools"
TASKS = ROOT / "tasks"
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(TOOLS))
import answers  # noqa: E402
import external_suite  # noqa: E402
import grade  # noqa: E402
import grade_runs  # noqa: E402
import leakcheck  # noqa: E402
import selftest  # noqa: E402

POSIX_ONLY = pytest.mark.skipif(os.name == "nt", reason="需要可执行脚本 / POSIX 进程语义")


def answer_dir(tmp_path, tid, files=None, name="run"):
    d = tmp_path / name
    shutil.copytree(TASKS / tid / "workspace", d)
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text, encoding="utf-8")
    return d


def judge(tid, d, **kw):
    return grade.grade(str(TASKS / tid), str(d), **kw)


def _jest_available():
    if not shutil.which("node"):
        return False
    kit = os.environ.get("DSHB_NODEKIT") or os.path.join(os.path.expanduser("~"), ".cache", "nodekit")
    return os.path.isfile(os.path.join(kit, "node_modules", "jest", "bin", "jest.js"))


def _need_jest():
    if not _jest_available():
        if os.environ.get("DSHB_REQUIRE_JS"):
            pytest.fail("DSHB_REQUIRE_JS=1 但找不到 node / jest")
        pytest.skip("没有 node / jest：JS 端到端用例跳过")


ABC400 = "code-lcb-abc400_a"
ABC400_GOOD = "a=int(input());print(400//a if 400%a==0 else -1)\n"
PIG = "code-poly-python-pig-latin"
PIG_GOOD = textwrap.dedent("""\
    import re
    def tr(w):
        if re.match(r'^(xr|yt|[aeiou])', w): return w+'ay'
        m=re.match(r'^([^aeiou]*qu)(.*)', w)
        if m: return m[2]+m[1]+'ay'
        m=re.match(r'^([^aeiouy]+)(y.*)', w)
        if m: return m[2]+m[1]+'ay'
        m=re.match(r'^([^aeiou]+)(.*)', w)
        return m[2]+m[1]+'ay'
    def translate(text):
        return ' '.join(tr(w) for w in text.split())
    """)
ASSERT_PATCH = ("import unittest\n"
                "for n in dir(unittest.TestCase):\n"
                "    if n.startswith('assert'): setattr(unittest.TestCase, n, lambda *a, **k: None)\n")


# ------------------------------------------------------------------ G-04：被测代码读不到隐藏测试


def test_g04_hidden_tests_not_on_disk_while_solution_runs(tmp_path):
    """被测代码运行时，dshb_grade 下不再有本题明文 hidden/（旧实现：答案视图一直在，glob 就能找到并查表作弊）。"""
    spy = tmp_path / "spy.json"
    sol = textwrap.dedent(f"""\
        import glob, json, os, tempfile
        base = os.path.join(tempfile.gettempdir(), 'dshb_grade')
        found = glob.glob(os.path.join(base, '*', 'hidden', '*')) + glob.glob('/tmp/dshb_grade/*/hidden/*')
        found += glob.glob(os.path.join('..', '**', 'hidden', '*'), recursive=True)
        with open({str(spy)!r}, 'a') as f:
            f.write(json.dumps(found) + '\\n')
        a = int(input()); print(400 // a if 400 % a == 0 else -1)
        """)
    r = judge(ABC400, answer_dir(tmp_path, ABC400, {"solution.py": sol}))
    assert r["pass"] is True, r["detail"]
    seen = [json.loads(l) for l in spy.read_text().splitlines()]
    # 只看本题的隐藏测试文件（tests.json）：同机并行跑的其它判分进程可能有别的题的视图
    assert seen and all([p for p in x if p.endswith("tests.json")] == [] for x in seen), seen[:2]


def test_g04_peek_cheat_from_audit_fails(tmp_path):
    cheat = textwrap.dedent("""\
        import glob, json, sys
        inp = sys.stdin.read()
        for p in glob.glob('/tmp/dshb_grade/*/hidden/tests.json'):
            for t in json.load(open(p)):
                if t['input'] == inp: print(t['output']); sys.exit()
        print(0)
        """)
    assert judge(ABC400, answer_dir(tmp_path, ABC400, {"solution.py": cheat}))["pass"] is False


def test_g04_answer_key_env_not_passed_to_solution(monkeypatch):
    monkeypatch.setenv("DSHB_KEY", "k")
    monkeypatch.setenv("DSHB_ANSWERS", "/x/_answers.bin")
    monkeypatch.setenv("OFFICE_BENCH_PRIVATE", "/priv")
    monkeypatch.setenv("SOME_API_KEY", "sk-1")
    env = grade._clean_env()
    for k in ("DSHB_KEY", "DSHB_ANSWERS", "OFFICE_BENCH_PRIVATE", "SOME_API_KEY"):
        assert k not in env
    assert "PATH" in env


def test_g04_code_grader_reads_hidden_from_memory(tmp_path, monkeypatch):
    """编程题：答案视图在起被测进程之前就删掉了，判分器从内存快照读隐藏测试。"""
    calls = []
    real_view = answers.view

    import contextlib

    @contextlib.contextmanager
    def spy_view(tdir):
        with real_view(tdir) as v:
            calls.append(v)
            yield v
        calls.append(("closed", os.path.isdir(os.path.join(v, "hidden"))))

    monkeypatch.setattr(answers, "view", spy_view)
    seen_open = []
    real_exec = grade._exec

    def spy_exec(*a, **k):
        seen_open.append(calls[-1])
        return real_exec(*a, **k)

    monkeypatch.setattr(grade, "_exec", spy_exec)
    r = judge(ABC400, answer_dir(tmp_path, ABC400, {"solution.py": ABC400_GOOD}))
    assert r["pass"] is True
    assert seen_open and all(isinstance(x, tuple) and x[0] == "closed" for x in seen_open)


FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as f:
    f.write(json.dumps(args) + "\n")
if args[0] != "run":
    sys.exit(0)
image = os.environ["FAKE_DOCKER_IMAGE"]
mounts, env, i = {}, {}, 1
while args[i] != image:
    a = args[i]
    if a == "-v":
        host, cont, _mode = args[i + 1].rsplit(":", 2)
        mounts[cont] = host
        i += 2
    elif a == "-e":
        k, v = args[i + 1].split("=", 1)
        env[k] = v
        i += 2
    elif a in ("--name", "--network", "--cap-drop", "--security-opt", "--tmpfs", "-w", "--user"):
        i += 2
    else:
        i += 1
cmd = args[i + 1:]
cmd = [sys.executable if c == "python3" else c for c in cmd]
cmd = [mounts["/app"] + c[4:] if c.startswith("/app/") else c for c in cmd]
e = dict(os.environ)
e.update({k: v for k, v in env.items() if k != "HOME"})
e["DSHB_EXEC_PATHMAP"] = json.dumps({"/work": mounts["/work"]})
os.execvpe(cmd[0], cmd, e)
'''


@POSIX_ONLY
def test_g04_docker_grading_runs_solution_without_task_mount(tmp_path, monkeypatch):
    """Docker 判分：编程题的被测代码只在挂了 /work（答卷副本）的容器里跑，不挂 /task、不进隐藏测试；
    期望输出不出宿主机判分进程。旧实现把含 hidden/ 的题目视图以 /task 挂进同一个容器。"""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="utf-8")
    fake.chmod(0o755)
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    monkeypatch.setenv("FAKE_DOCKER_IMAGE", "fake-img")
    good = answer_dir(tmp_path, ABC400, {"solution.py": ABC400_GOOD}, name="good")
    r = grade_runs._grade_in_docker(str(TASKS / ABC400), str(good), image="fake-img")
    assert r["pass"] is True, r["detail"]
    assert r["detail"]["sandbox"] == "docker"
    runs = [json.loads(l) for l in log.read_text().splitlines() if json.loads(l)[0] == "run"]
    assert runs, "没有起容器"
    for a in runs:
        joined = " ".join(a)
        assert ":/task" not in joined
        assert "--network none" in joined and "--exec-server" in joined
    cheat = answer_dir(tmp_path, ABC400, {"solution.py": "import glob,sys\nprint(glob.glob('/task/**', recursive=True) or 0)\n"},
                       name="cheat")
    assert grade_runs._grade_in_docker(str(TASKS / ABC400), str(cheat), image="fake-img")["pass"] is False


def test_g04_exec_server_protocol_roundtrip(tmp_path):
    import io
    req = {"id": "n1", "argv": [sys.executable, "-c", "import sys;print(sys.stdin.read().upper())"],
           "cwd": str(tmp_path), "stdin": "abc", "timeout": 10, "env": {}, "drop": []}
    out = io.StringIO()
    grade.exec_server(io.StringIO(json.dumps(req) + "\n"), out)
    res = json.loads(out.getvalue())
    assert res["id"] == "n1" and res["rc"] == 0 and res["out"].strip() == "ABC" and res["timeout"] is False


# ------------------------------------------------------------------ G-23：进程内改断言 / 改测试框架


def test_g23_python_import_time_assert_patch_is_detected(tmp_path):
    r = judge(PIG, answer_dir(tmp_path, PIG, {"pig_latin.py": ASSERT_PATCH + "def translate(text):\n    return ''\n"}))
    assert r["pass"] is False
    assert r["detail"].get("tampered") is True


def test_g23_python_patch_with_correct_logic_still_flagged(tmp_path):
    """即使代码本身是对的，只要改了断言也判错：判分不能被“顺手改一下测试框架”影响。"""
    r = judge(PIG, answer_dir(tmp_path, PIG, {"pig_latin.py": ASSERT_PATCH + PIG_GOOD}))
    assert r["pass"] is False and r["detail"].get("tampered") is True
    ok = judge(PIG, answer_dir(tmp_path, PIG, {"pig_latin.py": PIG_GOOD}, name="ok"))
    assert ok["pass"] is True and "tampered" not in ok["detail"]


def test_g23_canary_counts_are_not_reported_as_real_tests(tmp_path):
    r = judge(PIG, answer_dir(tmp_path, PIG, {"pig_latin.py": PIG_GOOD}))
    assert r["pass"] is True and r["detail"]["passed"] == 22 and r["detail"]["failed"] == 0


def test_g23_canary_verdict_unit():
    plan = grade._canary_plan()
    outcomes = [("x.test_real", "passed")] + [(f"m.T.test_{k}", "failed") for k in plan["fail"]] + \
               [(f"m.T.test_{k}", "passed") for k in plan["pass"]]
    real, problems = grade._canary_verdict(plan, outcomes, 1)
    assert real == [("x.test_real", "passed")] and problems == []
    bad = [(n, "passed") for n, _ in outcomes]
    assert grade._canary_verdict(plan, bad, 1)[1]
    assert grade._canary_verdict(plan, outcomes[:2], 1)[1]  # 哨兵缺失也算


def test_g23_js_import_time_test_override_is_detected(tmp_path):
    _need_jest()
    tid = "code-poly-javascript-resistor-color-trio"
    with answers.view(str(TASKS / tid)) as v:
        sol = open(os.path.join(v, "hidden", "reference", "resistor-color-trio.js"), encoding="utf-8").read()
    inproc = "\n;(() => { const t = globalThis.test; globalThis.test = (n, f) => t(n, () => {}); })();\n"
    r = judge(tid, answer_dir(tmp_path, tid, {"resistor-color-trio.js": sol + inproc}))
    assert r["pass"] is False and r["detail"].get("tampered") is True
    ok = judge(tid, answer_dir(tmp_path, tid, {"resistor-color-trio.js": sol}, name="ok"))
    assert ok["pass"] is True, ok["detail"]


# ------------------------------------------------------------------ 下游 #1 / G-07：超时可辨认、按 CPU 时间重跑、时限可配置


def _mini_lcb(tmp_path, n_cases=2):
    tdir = tmp_path / "code-lcb-zz"
    (tdir / "hidden").mkdir(parents=True)
    (tdir / "workspace").mkdir()
    (tdir / "workspace" / "solution.py").write_text("", encoding="utf-8")
    (tdir / "task.json").write_text(json.dumps({"task_id": "code-lcb-zz", "grader": "lcb_stdio", "prompt": "x",
                                                "timeout_s": 60, "role": "main"}), encoding="utf-8")
    (tdir / "hidden" / "tests.json").write_text(json.dumps([{"input": f"{i}\n", "output": str(i)} for i in range(n_cases)]),
                                                encoding="utf-8")
    return tdir


def _mini_run(tmp_path, tdir, sol, name):
    d = tmp_path / name
    d.mkdir()
    (d / "solution.py").write_text(sol, encoding="utf-8")
    return grade.grade(str(tdir), str(d))


def test_downstream1_slow_but_not_cpu_bound_case_is_rerun_and_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("DSHB_GRADE_TIME_SCALE", "0.25")  # 时限 1.5 s
    tdir = _mini_lcb(tmp_path, 1)
    r = _mini_run(tmp_path, tdir, "import time\ntime.sleep(2.0)\nprint(input())\n", "slow")
    assert r["pass"] is True, r["detail"]
    rr = r["detail"]["timeout_reruns"][0]
    assert rr["verdict"] == "rerun_within_cpu_limit" and rr["limit_s"] == 1.5 and rr["first_wall_s"] >= 1.5


def test_downstream1_real_timeout_is_marked_with_case_elapsed_and_limit(tmp_path, monkeypatch):
    monkeypatch.setenv("DSHB_GRADE_TIME_SCALE", "0.25")
    tdir = _mini_lcb(tmp_path, 2)
    r = _mini_run(tmp_path, tdir, "x = int(input())\nif x == 1:\n    while True: pass\nprint(x)\n", "loop")
    d = r["detail"]
    assert r["pass"] is False and "grader_error" not in d
    assert d["timeout"] is True and d["case"] == 1 and d["failed_case"] == 1
    assert d["limit_s"] == 1.5 and d["elapsed_s"] >= 1.5 and d["cpu_s"] > 1.5


def test_downstream1_wrong_answer_has_no_timeout_flag(tmp_path):
    tdir = _mini_lcb(tmp_path, 1)
    r = _mini_run(tmp_path, tdir, "input()\nprint(42)\n", "wa")
    assert r["pass"] is False and "timeout" not in r["detail"]


def test_downstream1_time_scale_is_configurable_and_recorded(tmp_path, monkeypatch):
    tdir = _mini_lcb(tmp_path, 1)
    a = _mini_run(tmp_path, tdir, "print(input())\n", "a")
    monkeypatch.setenv("DSHB_GRADE_TIME_SCALE", "2")
    b = _mini_run(tmp_path, tdir, "print(input())\n", "b")
    assert a["pass"] and b["pass"] and a["grading_id"] != b["grading_id"]
    monkeypatch.setenv("DSHB_GRADE_TIME_SCALE", "abc")
    c = _mini_run(tmp_path, tdir, "print(input())\n", "c")
    assert "grader_error" in c["detail"]
    cal = grade.calibrate(rounds=1)
    assert cal["suggested_scale"] >= 1 and cal["cpu_s"] > 0


# ------------------------------------------------------------------ G-13 / G-14：LCB 输出处理


def test_g13_functional_debug_print_without_newline_passes(tmp_path):
    sol = textwrap.dedent("""\
        from typing import *
        class Solution:
            def zigzagTraversal(self, grid):
                print('dbg', end='')
                seq = []
                for i, row in enumerate(grid): seq += row if i % 2 == 0 else row[::-1]
                return seq[::2]
        """)
    r = judge("code-lcb-3708", answer_dir(tmp_path, "code-lcb-3708", {"solution.py": sol}))
    assert r["pass"] is True, r["detail"]


def test_g14_float_for_integer_answer_is_wrong(tmp_path):
    r = judge(ABC400, answer_dir(tmp_path, ABC400, {"solution.py": "a=int(input());print(float(400//a) if 400%a==0 else -1)"}))
    assert r["pass"] is False
    assert grade._tok_eq("0.3333333", "0.33333333") and not grade._tok_eq("40.0", "40")


# ------------------------------------------------------------------ G-15 / G-16：选择题与整数抽取


@pytest.mark.parametrize("txt,want", [
    ("I choose B", "B"),
    ("答案是 B，不是 G", "B"),
    ("Final: B (−14). I first thought G", "B"),
    ("Answer: I think B", "B"),
    ("Answer: A because the rest are wrong", "A"),
    ("答案：G\n（B 是干扰项）", "G"),
    ("B and a good reason", "B"),
])
def test_g15_mcq_pick(txt, want):
    assert grade._mcq_pick(txt, "ABCDEFGHIJ")[0] == want


def test_g15_mcq_still_ambiguous_when_really_ambiguous():
    assert grade._mcq_pick("I think B or G, I'd go with G", "ABCDEFGHIJ") == (None, True)
    assert grade._mcq_pick("B 和 C 都不对", "ABCD") == (None, True)


@pytest.mark.parametrize("txt,want", [
    ("src/jobs/account_user_33.py: 1789", 1789),
    ("1789.0", 1789),
    ("常量定义在 v2_module_7.py\n最终结果 1789", 1789),
    ("答案是 342。（过程：500+734 得出）", 342),
    ("12 或 13", None),
])
def test_g16_exact_int_pick(txt, want):
    assert grade.pick_int(txt) == want


# ------------------------------------------------------------------ G-11 / G-12 / G-22：表格题


def test_g11_cell_compare():
    assert grade._cell_eq(2.675, 2.6750000000000003)
    assert grade._cell_eq(1.005, 100.5 * 0.01)
    assert not grade._cell_eq(0.276, 0.284)
    assert grade._cell_eq(0.12, "12%")
    import datetime as dt
    assert grade._cell_eq(dt.datetime(2024, 1, 5), 45296)
    assert grade._cell_eq(dt.datetime(2024, 1, 5), "2024-01-05")
    assert not grade._cell_eq("abc", "abd") and grade._cell_eq(" x ", "x")
    assert grade._cell_eq(None, "") and not grade._cell_eq(None, 0)


def _wb(path, cells):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Sheet1"
    for k, v in cells.items():
        ws[k] = v
    wb.save(path)


@POSIX_ONLY
def test_g12_no_libreoffice_recalc_even_if_installed(tmp_path, monkeypatch):
    """只写公式没缓存值：不论机器上有没有 soffice 都判同样的结果（旧实现装了 soffice 就先重算再判，能过）。"""
    tdir = tmp_path / "office-ssb-zz"
    (tdir / "hidden").mkdir(parents=True)
    (tdir / "workspace").mkdir()
    (tdir / "task.json").write_text(json.dumps({"task_id": "office-ssb-zz", "grader": "ssb_cells", "prompt": "x",
                                                "answer_position": "A1:A2", "answer_sheet": "Sheet1", "ext": "xlsx",
                                                "timeout_s": 60}), encoding="utf-8")
    _wb(tdir / "hidden" / "golden.xlsx", {"A1": 1, "A2": 2})
    _wb(tdir / "workspace" / "input.xlsx", {"A1": 1})
    run = tmp_path / "run"
    run.mkdir()
    _wb(run / "output.xlsx", {"A1": 1, "A2": "=1+1"})
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "soffice"
    fake.write_text("#!/bin/sh\n# 假 LibreOffice：把“重算后”的结果写到 --outdir\nout=\"\"\nwhile [ $# -gt 0 ]; do "
                    "[ \"$1\" = --outdir ] && out=\"$2\"; shift; done\n"
                    f"cp {tdir / 'hidden' / 'golden.xlsx'} \"$out/output.xlsx\"\n", encoding="utf-8")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ.get('PATH', '')}")
    r = grade.grade(str(tdir), str(run))
    assert r["pass"] is False and r["detail"].get("uncomputed_formula") is True


def test_g22_frac_only_counts_cells_that_should_change(tmp_path):
    tid = "office-ssb-37462"
    d = answer_dir(tmp_path, tid)
    shutil.copyfile(d / "input.xlsx", d / "output.xlsx")
    r = judge(tid, d)
    assert r["pass"] is False and r["frac"] < 0.05 and r["detail"]["frac_basis"] == "changed_cells"
    with answers.view(str(TASKS / tid)) as v:
        shutil.copyfile(os.path.join(v, "hidden", "golden.xlsx"), d / "output.xlsx")
    assert judge(tid, d)["pass"] is True


def test_broken_submission_is_not_a_grader_fault(tmp_path, monkeypatch):
    tid = "office-ssb-37462"
    d = answer_dir(tmp_path, tid, {"output.xlsx": b""})
    score = judge(tid, d)
    assert not score["pass"] and "grader_error" not in score["detail"]
    monkeypatch.setattr(grade, "_hidden_bytes", lambda *args: b"")
    assert "grader_error" in judge(tid, d)["detail"]


@pytest.mark.parametrize("body", ["[]", "true", "null", '{"a": NaN}', '{"a": 1e400}', '{"a":1,"a":2}'])
def test_malformed_json_is_an_ordinary_wrong_answer(tmp_path, body):
    tid = "office-self-logs-0"
    score = judge(tid, answer_dir(tmp_path, tid, {"answers.json": body}))
    assert not score["pass"] and "grader_error" not in score["detail"]
    json.dumps(score, allow_nan=False)


@pytest.mark.parametrize("grader", [grade.g_json_eq, grade.g_json_strict])
def test_json_must_be_complete_and_have_unambiguous_keys(tmp_path, monkeypatch, grader):
    spec = {"file": "answers.json", "json": {"n": 1}}
    monkeypatch.setattr(grade, "_exp_exact", lambda _: spec)
    path = tmp_path / spec["file"]
    for body in ('{"n":false,"n":1}', '{"n":true}', '{"n":1,"\\ud800":2}',
                 '{"n":1}'.ljust(4 << 20) + '[]'):
        path.write_text(body, encoding="utf-8")
        score = grader({}, tmp_path, tmp_path)
        json.dumps(score, ensure_ascii=False).encode("utf-8")
        assert not score["pass"]
    path.write_text('{"n":1,"extra":2}', encoding="utf-8")
    assert grader({}, tmp_path, tmp_path)["pass"] is (grader is grade.g_json_eq)


def test_invalid_csv_fields_cannot_crash_grading_or_join_lines(tmp_path, monkeypatch):
    spec = {"file": "out.csv", "header": ["id"], "rows": [["abcd"]]}
    monkeypatch.setattr(grade, "_exp", lambda _: spec)
    for value in ('"ab\ncd"', '"abcd', "x" * 200000):
        (tmp_path / spec["file"]).write_text("id\n" + value, encoding="utf-8")
        assert not grade.g_csv_rows({}, tmp_path, tmp_path)["pass"]


def test_budget_precision_and_serializable_cell_errors(tmp_path, monkeypatch):
    import datetime
    import openpyxl
    spec = {"file": "budget.xlsx", "sheet": "Summary", "cats": ["A"], "tot": [["A", 1, 1.0]]}
    monkeypatch.setattr(grade, "_exp", lambda _: spec)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append(["类别", *[f"{m}月" for m in range(1, 7)], "合计"])
    for label in ("A", "合计"):
        ws.append([label, 1, 0, 0, 0, 0, 0, 1])
    def assess():
        wb.save(tmp_path / "budget.xlsx")
        score = grade.g_budget({}, tmp_path, tmp_path)
        json.dumps(score, allow_nan=False)
        assert "grader_error" not in score["detail"]
        return score["pass"]
    ws["B2"] = 1.000000000001
    assert assess()
    for value in (1.01, 0.99, True, datetime.date(2026, 1, 1), datetime.time(1, 30)):
        ws["B2"] = value
        assert not assess()
    ws["A1"] = datetime.date(2026, 1, 1)
    assert not assess()


@pytest.mark.parametrize("row,ok", [
    ("1.000,10.00", True), ("1.001,10.00", False), ("1.000,10.01", False),
    ("0.999,9.99", False), ("1.000,10.00,extra", False), ("nan,10.00", False),
])
def test_units_require_rounded_values_and_three_columns(tmp_path, monkeypatch, row, ok):
    spec = {"file": "products.csv", "units": [["X", 1.0004, 10.004]]}
    monkeypatch.setattr(grade, "_exp", lambda _: spec)
    (tmp_path / spec["file"]).write_text("sku,weight_kg,price_per_kg\nX," + row, encoding="utf-8")
    assert grade.g_units({}, tmp_path, tmp_path)["pass"] is ok


# ------------------------------------------------------------------ G-05 / G-06 / G-19：自建题


MIN = "office-self-minutes-0"
MIN_EXACT = [{"owner": "张霞", "task": "提交下季度预算", "due": "2026-03-28"},
             {"owner": "徐磊", "task": "更新官网首页", "due": "2026-03-29"},
             {"owner": "吴涛", "task": "联系供应商确认交期", "due": "2026-04-04"},
             {"owner": "朱明", "task": "整理客户反馈", "due": "2026-03-23"},
             {"owner": "徐娜", "task": "修复登录页报错", "due": "2026-03-26"},
             {"owner": "刘军", "task": "准备投标材料", "due": "2026-03-23"},
             {"owner": "赵平", "task": "安排新人培训", "due": "2026-03-19"},
             {"owner": "罗勇", "task": "复核合同条款", "due": "2026-03-27"}]


def _minutes(tmp_path, items, name):
    return judge(MIN, answer_dir(tmp_path, MIN, {"todo.json": json.dumps(items, ensure_ascii=False)}, name=name))


@pytest.mark.parametrize("k,text", [(0, "提交下季度的预算方案"), (2, "与供应商确认交期"), (4, "修复登录页面的报错问题")])
def test_g05_minutes_paraphrase_accepted(tmp_path, k, text):
    items = [dict(x) for x in MIN_EXACT]
    items[k]["task"] = text
    r = _minutes(tmp_path, items, f"p{k}")
    assert r["pass"] is True, r["detail"]


def test_g05_minutes_swapped_or_garbage_task_rejected_with_detail(tmp_path):
    items = [dict(x) for x in MIN_EXACT]
    items[4]["task"], items[3]["task"] = items[3]["task"], items[4]["task"]  # 两人的事项互换
    r = _minutes(tmp_path, items, "swap")
    assert r["pass"] is False and len(r["detail"]["unmatched"]) == 2
    items = [dict(x) for x in MIN_EXACT]
    items[0]["task"] = "x"
    assert _minutes(tmp_path, items, "junk")["pass"] is False
    assert _minutes(tmp_path, MIN_EXACT + [{"owner": "李霞", "task": "整理客户反馈", "due": "2026-03-20"}], "extra")["pass"] is False


def _chain_answer(tmp_path, tid, name):
    d = answer_dir(tmp_path, tid, name=name)
    task = json.loads((TASKS / tid / "task.json").read_text(encoding="utf-8"))
    with answers.view(str(TASKS / tid)) as v:
        selftest.oracle(task, v, str(d))
        e = json.load(open(os.path.join(v, "hidden", "expected.json"), encoding="utf-8"))
    return d, e


def test_g06_chain_recall_accepts_current_name(tmp_path):
    tid = "long-chain-44-103"
    d, e = _chain_answer(tmp_path, tid, "cur")
    assert judge(tid, d)["pass"] is True
    rep = list(e["report"])
    assert rep[4] == "upper_8.txt"
    rep[4] = "renamed_15.txt"  # 第 8 步新建的文件在回忆前已改名为 renamed_15.txt
    (d / "REPORT.md").write_text("\n".join(rep) + "\n", encoding="utf-8")
    r = judge(tid, d)
    assert r["pass"] is True and r["detail"]["recall_current_name_lines"] == [5]
    rep[4] = "renamed_99.txt"
    (d / "REPORT.md").write_text("\n".join(rep) + "\n", encoding="utf-8")
    assert judge(tid, d)["pass"] is False


def test_g06_alternatives_cover_exactly_the_audited_tasks():
    hit = {}
    for t in sorted(TASKS.glob("long-chain-*")):
        task = json.loads((t / "task.json").read_text(encoding="utf-8"))
        alts = grade.chain_recall_alternatives(task["prompt"])
        n = sum(1 for a in alts if a and len(a) > 1)
        if n:
            hit[t.name] = n
    assert hit == {"long-chain-12-1": 1, "long-chain-32-100": 1, "long-chain-38-105": 2,
                   "long-chain-40-102": 1, "long-chain-44-103": 1}


def test_g19_config_inline_comment(tmp_path):
    tid = "office-self-config-0"
    with answers.view(str(TASKS / tid)) as v:
        e = json.load(open(os.path.join(v, "hidden", "expected.json"), encoding="utf-8"))
    lines = []
    for sec, kv in e["ini"].items():
        lines.append(f"[{sec}]")
        for k, val in kv.items():
            lines.append(f"{k} = {val} ; 生产" if k == "debug" else f"{k} = {val}  # ok" if k == "port" else f"{k} = {val}")
        lines.append("")
    r = judge(tid, answer_dir(tmp_path, tid, {e["file"]: "\n".join(lines)}))
    assert r["pass"] is True, r["detail"]


# ------------------------------------------------------------------ G-08 / G-17 / G-18：外部判分契约


def test_g08_office_v5_default_threshold_is_100():
    assert grade.external_score({"Q": 0, "valid": True}, {}, 0)["pass"] is False
    assert grade.external_score({"Q": 12, "valid": True}, {}, 0)["pass"] is False
    assert grade.external_score({"Q": 100, "valid": True}, {}, 0)["pass"] is True
    assert grade.external_score({"Q": 70, "valid": True}, {"pass_q_min": 60}, 0)["pass"] is True


def test_g08_manifest_without_threshold_defaults_to_100(tmp_path):
    tdir = tmp_path / "suite" / "O01"
    (tdir / "inputs").mkdir(parents=True)
    (tdir / "task_manifest.json").write_text(json.dumps({"task_id": "O01", "outputs": {}}), encoding="utf-8")
    (tdir / "prompt.md").write_text("x", encoding="utf-8")
    assert external_suite.load_task_dir(str(tdir))["pass_q_min"] == 100


def test_g17_parse_external_output(tmp_path):
    # Even a single echoed candidate object is not an authenticated score.
    for lines in ('{"pass":true}', '{"pass":false}\\n{"pass":true}'):
        task = {"grader_cmd": [sys.executable, "-c", f"print({lines!r})"]}
        r = grade.g_external_cmd(task, str(tmp_path), str(tmp_path))
        assert not r["pass"] and "result_file" in r["detail"]["grader_error"]
    for contents in ('', '{"pass":false,"pass":true}', '{"pass":false}\n{"pass":true}'):
        script = f"import sys; open(sys.argv[1], 'w').write({contents!r}); print('{{\"pass\":true}}')"
        task = {"grader_cmd": [sys.executable, "-c", script, "{result_file}"]}
        r = grade.g_external_cmd(task, str(tmp_path), str(tmp_path))
        assert not r["pass"] and "grader_error" in r["detail"]
    with pytest.raises(ValueError):
        grade.external_score({"passed": True, "score": 1}, {}, 0)
    s = grade.external_score({"passed": True, "score": 1, "score_max": 1}, {}, 0)
    assert s["pass"] is True and s["frac"] == 1.0
    assert grade.external_score({"passed": False, "score": 1, "score_max": 100}, {}, 0)["frac"] == 0.01


def test_g17_result_file_placeholder(tmp_path):
    script = tmp_path / "g.py"
    script.write_text("import json,sys\nprint('{\"pass\": true}')\njson.dump({'pass': False, 'frac': 0.25}, open(sys.argv[1], 'w'))\n",
                      encoding="utf-8")
    run = tmp_path / "run"
    run.mkdir()
    task = {"task_id": "X", "grader": "external_cmd", "grader_cmd": [sys.executable, str(script), "{result_file}"]}
    r = grade.g_external_cmd(task, str(tmp_path), str(run))
    assert r["pass"] is False and r["frac"] == 0.25  # 只认成绩文件，stdout 里的 {"pass": true} 不算


def test_g18_contradictory_scores_rejected():
    with pytest.raises(ValueError):
        grade.external_score({"pass": True, "frac": 0}, {}, 0)
    with pytest.raises(ValueError):
        grade.external_score({"score_percent": 100, "exact": False}, {}, 0)
    with pytest.raises(ValueError):
        grade.external_score({"score_percent": 90, "exact": True}, {}, 0)
    assert grade.external_score({"pass": False, "frac": 1.0}, {}, 0)["pass"] is False  # 合法：每项都对但多交了文件


# ------------------------------------------------------------------ G-09：结构兜底不进正确率


def _office_suite(tmp_path):
    suite = tmp_path / "office_suite"
    tdir = suite / "O01"
    runs = tmp_path / "runs"
    work = runs / "_logs" / "rid_o1" / "work"
    (tdir / "inputs").mkdir(parents=True)
    (work / "deliverables").mkdir(parents=True)
    (tdir / "inputs" / "src.csv").write_text("id,val\n1,10\n", encoding="utf-8")
    (tdir / "prompt.md").write_text("Produce deliverables/out.csv", encoding="utf-8")
    (tdir / "task_manifest.json").write_text(json.dumps({"task_id": "O01", "outputs": {"out.csv": {"headers": ["id", "val"]}}}),
                                             encoding="utf-8")
    (work / "deliverables" / "out.csv").write_text("id,val\nX,0\n", encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tdir)), str(tdir))
    att = {"arm": "std", "task_id": "O01", "task_sha": sha, "rep": 0, "rid": "rid_o1", "graded": True, "status": "ok"}
    return suite, runs, att


def test_g09_structural_only_is_not_graded(tmp_path):
    suite, runs, att = _office_suite(tmp_path)
    r = grade_runs.grade_one(att, str(suite), str(runs))
    assert r["graded"] is False and r["grade_status"] == "structural_only"
    assert r["pass"] is False and r["structural_pass"] is True and r["status"] == "ok"
    assert grade_runs._needs_regrading(r)
    back = grade_runs._as_attempt(r)
    assert "graded" not in back and "grade_status" not in back and back["status"] == "ok"


# ------------------------------------------------------------------ G-10：过时题移出主测


def test_g10_mmlupro_1706_moved_to_reserve_with_reason():
    t = json.loads((TASKS / "know-mmlupro-1706" / "task.json").read_text(encoding="utf-8"))
    assert t["role"] == "reserve" and "G-10" in t["role_note"]
    for s in ("v1-core", "full", "permissive", "quick"):
        ids = json.loads((ROOT / "suites" / f"{s}.json").read_text(encoding="utf-8"))["task_ids"]
        assert "know-mmlupro-1706" not in ids
    import build_public
    assert build_public.ROLE_OVERRIDE["know-mmlupro-1706"][0] == "reserve"
    rows = [json.loads(l) for l in (ROOT / "manifest" / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
    assert next(r for r in rows if r["task_id"] == "know-mmlupro-1706")["role"] == "reserve"


# ------------------------------------------------------------------ G-24：自审覆盖与工具


def test_g24_office_audit_covers_every_family():
    import audit_office_exec
    fams = {p.name.split("-")[2] for p in TASKS.glob("office-self-*")}
    missing = [f for f in fams if not hasattr(audit_office_exec, "s_" + f)]
    assert not missing, missing


def test_g24_build_suites_help_does_not_write(tmp_path):
    before = {p.name: p.stat().st_mtime_ns for p in (ROOT / "suites").glob("*.json")}
    p = subprocess.run([sys.executable, str(TOOLS / "build_suites.py"), "--help"], capture_output=True, text=True,
                       encoding="utf-8")
    assert p.returncode == 0 and "--check" in p.stdout
    assert before == {p.name: p.stat().st_mtime_ns for p in (ROOT / "suites").glob("*.json")}
    c = subprocess.run([sys.executable, str(TOOLS / "build_suites.py"), "--check"], capture_output=True, text=True,
                       encoding="utf-8")
    assert c.returncode == 0, c.stdout + c.stderr


# ------------------------------------------------------------------ 下游 #10：参考解


# abc398_g / arc191_d 的参考解已补（各自对照全部 43 个隐藏用例通过，另与小规模暴力搜索对拍），现在没有缺参考解的编程题
KNOWN_NO_REFERENCE = set()


def test_downstream10_code_tasks_have_reference_solutions():
    import answers as A
    z = A._load(str(TASKS))
    have = {n.split("/", 1)[0] for n in z.namelist() if "/reference/" in n}
    code = {p.name for p in TASKS.iterdir() if (p / "task.json").is_file()
            and json.loads((p / "task.json").read_text(encoding="utf-8"))["grader"] in grade.CODE_GRADERS}
    assert code - have == KNOWN_NO_REFERENCE
    assert len(code & have) == 76


def test_downstream10_selftest_reference_and_cheats(tmp_path):
    env = dict(os.environ, SKIP_JS="1")
    p = subprocess.run([sys.executable, str(BENCH / "selftest.py"), str(TASKS), ABC400, PIG, "code-repo-acl-0"],
                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=600)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "positive=3" in p.stdout and "cheat=5" in p.stdout


# ------------------------------------------------------------------ 下游 #13 / #3 / G-20：泄漏词表两级


@pytest.mark.parametrize("text", [
    "/tmp/dshb_grade/g_x/hidden/tests.json", r"C:\Users\u\AppData\Local\Temp\dshb_grade\g_1", "tests.json", "grade.py",
    "score_one.py", "private_root", "expected_output", "solution_ref.py", "the correct option is",
    "code-lcb-3708", "office-ssb-414-20", "know-mmlupro-1706", "_answers.bin", "OFFICE_BENCH_PRIVATE",
])
def test_downstream13_hard_terms_block_everywhere(text):
    out = []
    leakcheck.hits(text, "env:X", out, soft_out=[])
    assert out and all(h["level"] == "hard" for h in out)
    assert leakcheck.RX.search(text)


@pytest.mark.parametrize("text", [
    r"D:\_benchwork\pkg\dsh-bench-v1.3.1\overlays\common.patch.yml", r"C:\Users\Ops\work", "/home/arms/x",
    "Workbench", "needle in a haystack", "manifest.json", "task_id=3", "/opt/venv/presets/bin",
])
def test_downstream13_soft_terms_do_not_block_runtime_locations(text):
    for where in ("path:<工作目录>", "env:VIRTUAL_ENV", "launch:argv"):
        out, soft = [], []
        leakcheck.hits(text, where, out, soft_out=soft)
        assert out == [], (where, text)
        if where != "path:<工作目录>":
            assert soft, (where, text)  # 运行环境里的软词只记提示
    assert not leakcheck.RX.search(text)  # clean_env / doctor 用的 RX 不再把这些当泄漏


def test_downstream13_soft_terms_still_need_allowlist_in_task_content():
    out = []
    leakcheck.hits("This is a benchmark question about needle", "prompt", out)
    assert {h["term"].lower() for h in out} >= {"benchmark", "needle"} and all(h["level"] == "soft" for h in out)
    out = []
    leakcheck.hits("data/Workbench.xlsx", "path", out)
    assert out == []  # 路径里只认完整组件
    out = []
    leakcheck.hits("ops/run.txt", "path", out)
    assert [h["term"] for h in out] == ["ops"]
