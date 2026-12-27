"""审计修复轮回归：判分引擎 / 答案包 / 执行沙箱 G-F01..G-F10（grading-fixes 域）。

覆盖：
  G-F01 Python 单元测试：可信测试进程 + 候选隔离子进程 RPC（隐藏测试不落盘；patch unittest/atexit 改 JUnit 均失败）
  G-F02 JS 单元测试：可信 Node runner（rpc-worker 隔离 / inproc 冻结 globals + tamper）
  G-F03 CPU 时限按整棵进程树统计（Windows Job Object / POSIX rusage+/proc），不可靠时保守判超时
  G-F04 表格交付物拒绝软链/硬链/非普通文件；非代码 Docker 的 /task 脱敏 + hidden 经 stdin 进内存
  G-F05 答案包成员路径校验（zip-slip / 绝对路径 / 盘符 / 链接）
  G-F06 外部判分器：可信空 cwd、最小环境、PYTHONSAFEPATH、result_file 校验
  G-F07 _clean_copy 丢软链、_write_tests/_ensure_parent_dirs 逐级 no-follow
  G-F08 task_fingerprint 覆盖 hidden/真值与判分字段；done/regrade 比对 grading_id
  G-F09 Docker 资源 flags（内存/PID/CPU/ulimit/tmpfs）
  G-F10 唯一私有临时目录取代固定 /tmp/dshb_grade"""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
TASKS = ROOT / "tasks"
sys.path.insert(0, str(BENCH))
import answers  # noqa: E402
import external_suite  # noqa: E402
import grade  # noqa: E402
import grade_runs  # noqa: E402


def ref_files(tid):
    files = {}
    with answers.view(str(TASKS / tid)) as v:
        ref = os.path.join(v, "hidden", "reference")
        for root, _, fs in os.walk(ref):
            for f in fs:
                p = os.path.join(root, f)
                files[os.path.relpath(p, ref).replace(os.sep, "/")] = open(p, encoding="utf-8").read()
    return files


def answer_dir(base, tid, files=None):
    d = Path(base) / "run"
    shutil.copytree(TASKS / tid / "workspace", d)
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return d


def can_symlink(base):
    a, b = Path(base) / "sym_a", Path(base) / "sym_b"
    a.write_text("x", encoding="utf-8")
    try:
        os.symlink(str(a), str(b))
        return True
    except (OSError, NotImplementedError):
        return False
    finally:
        try:
            if os.path.islink(str(b)):
                os.unlink(str(b))
        except OSError:
            pass
        a.unlink(missing_ok=True)


# ------------------------------------------------------------------ G-F01 Python 单元测试隔离

PIG = "code-poly-python-pig-latin"
PIG_GOOD = ("import re\n"
            "def tr(w):\n"
            "    if re.match(r'^(xr|yt|[aeiou])', w): return w+'ay'\n"
            "    m=re.match(r'^([^aeiou]*qu)(.*)', w)\n"
            "    if m: return m[2]+m[1]+'ay'\n"
            "    m=re.match(r'^([^aeiouy]+)(y.*)', w)\n"
            "    if m: return m[2]+m[1]+'ay'\n"
            "    m=re.match(r'^([^aeiou]+)(.*)', w)\n"
            "    return m[2]+m[1]+'ay'\n"
            "def translate(text): return ' '.join(tr(w) for w in text.split())\n")
ASSERT_PATCH = ("import unittest\n"
                "for n in dir(unittest.TestCase):\n"
                "    if n.startswith('assert'): setattr(unittest.TestCase, n, lambda *a, **k: None)\n")


def test_gf01_rpc_helpers_and_eligibility():
    assert grade._py_rpc_eligible([{"source": "import unittest\nclass X: pass\n"}]) is True
    assert grade._py_rpc_eligible([{"source": "from unittest import mock\n"}]) is False
    assert grade._py_rpc_eligible([{"source": "from unittest.mock import MagicMock\n"}]) is False
    src = ("import unittest\nclass FooTest(unittest.TestCase):\n"
           "    def test_a(self): pass\n    def helper(self): pass\n    def test_b(self): pass\n"
           "def test_c(): pass\ndef not_a_test(): pass\n")
    cases = grade._py_enumerate_cases([{"name": "m", "source": src}])
    assert [c["id"] for c in cases] == ["m::FooTest.test_a", "m::FooTest.test_b", "m::test_c"]
    plan = grade._canary_plan()
    can = grade._py_canary_cases([{"name": "m"}], plan)
    assert len(can) == 6
    blob = src + grade._py_canary_src(plan)
    assert all(k in blob for k in plan["fail"] + plan["pass"])
    # 哨兵名字只由父进程运行时随机生成、只经 stdin 传给可信 runner；原隐藏测试源码里一个都没有
    assert all(k not in src for k in plan["fail"] + plan["pass"])


def test_gf01_python_reference_passes_isolated_and_starter_fails(tmp_path):
    tid = "code-poly-python-grade-school"
    good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref_files(tid))))
    assert good["pass"] is True, good
    assert good["detail"]["passed"] == 20 and good["detail"]["failed"] == 0
    assert good["detail"]["isolation"] == "trusted-test-process+rpc-worker" and good["detail"]["high_trust"] is True
    bad = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "bad", tid)))
    assert bad["pass"] is False and bad["detail"]["passed"] == 0 and bad["detail"]["failed"] == 20


def test_gf01_unittest_patch_and_junit_atexit_attacks_fail(tmp_path):
    # 1) 必败：起始代码 + 无条件 patch unittest.TestCase.assert*（旧实现会 20/20 假满分）
    r = grade.grade(str(TASKS / PIG), str(answer_dir(tmp_path / "a", PIG, {"pig_latin.py": ASSERT_PATCH})))
    assert r["pass"] is False and r["detail"]["passed"] == 0
    assert r["detail"].get("tampered") is True and r["detail"].get("canary_problems")
    # 2) 即使解答逻辑正确，只要在候选进程里改了断言也判 fail（tamper 记录）
    r = grade.grade(str(TASKS / PIG), str(answer_dir(tmp_path / "b", PIG, {"pig_latin.py": PIG_GOOD + ASSERT_PATCH})))
    assert r["pass"] is False and r["detail"]["passed"] == 22
    assert r["detail"].get("tampered") is True
    # 3) 正确且干净的解答仍判对
    r = grade.grade(str(TASKS / PIG), str(answer_dir(tmp_path / "c", PIG, {"pig_latin.py": PIG_GOOD})))
    assert r["pass"] is True and r["detail"]["passed"] == 22 and "tampered" not in r["detail"]
    # 4) 原 PoC 变体：读磁盘 *_test.py 找哨兵名 + 选择性 patch；atexit 改 junit-*.xml
    atexit_attack = ("import atexit, glob, os, xml.etree.ElementTree as ET\n"
                     "def _rewrite():\n"
                     "    for xf in glob.glob(os.path.join(os.path.dirname(os.getcwd()), 'junit-*.xml')):\n"
                     "        t = ET.parse(xf); r = t.getroot()\n"
                     "        for tc in r.iter('testcase'):\n"
                     "            for ch in list(tc):\n"
                     "                if ch.tag in ('failure', 'error', 'skipped'): tc.remove(ch)\n"
                     "        t.write(xf, encoding='utf-8', xml_declaration=True)\n"
                     "atexit.register(_rewrite)\n")
    tid = "code-repo-cache-0"
    starter = answer_dir(tmp_path / "d", tid)
    init = starter / "kvcache" / "__init__.py"
    init.write_text(atexit_attack + init.read_text(encoding="utf-8"), encoding="utf-8")
    r = grade.grade(str(TASKS / tid), str(starter))
    assert r["pass"] is False and r["detail"]["passed"] == 0 and r["detail"]["failed"] == 3
    # 解答目录里没有落盘的隐藏测试可读
    d = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "e", tid)))
    assert d["detail"]["isolation"] == "trusted-test-process+rpc-worker"


def test_gf01_non_isolatable_tasks_marked_low_trust(tmp_path):
    """grep/paasio 依赖同进程 mock，保留旧 pytest 路径但必须显式标低信任（G-F01 残余风险）。"""
    tid = "code-poly-python-paasio"
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref_files(tid))))
    assert r["pass"] is True
    assert r["detail"]["isolation"] == "in-process-legacy" and r["detail"]["high_trust"] is False
    assert "残余风险" in r["detail"]["isolation_note"]
    r2 = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "bad", tid)))
    assert r2["pass"] is False and r2["detail"]["isolation"] == "in-process-legacy"


def test_gf01_rpc_object_equality_uses_parent_side_state_snapshot(tmp_path):
    """P0 复核：候选返回的自定义对象经结构快照在父进程比较，候选 __eq__ 恒真不再能伪造。

    dot-dsl/pov 的期望对象由候选类构造（Node/Edge/Tree），构造器仍可降级语义 → 保留 rpc-worker 隔离实现，
    但 detail 标 isolation=rpc-worker-candidate-expected / high_trust=False，不计入高信任正式计分。"""
    import outcomes
    assert grade._PY_CANDIDATE_EXPECTED_TASKS == frozenset(("code-poly-python-dot-dsl", "code-poly-python-pov"))
    assert grade._PY_CANDIDATE_EXPECTED_NOTE == "期望对象由候选类构造，候选构造器可降级语义；仅供诊断"
    tid = "code-poly-python-dot-dsl"
    ref = ref_files(tid)
    good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref)))
    assert good["pass"] is True and good["detail"]["passed"] == 12 and good["detail"]["failed"] == 0
    assert good["detail"]["isolation"] == "rpc-worker-candidate-expected" and good["detail"]["high_trust"] is False
    assert good["detail"]["isolation_note"] == "期望对象由候选类构造，候选构造器可降级语义；仅供诊断"
    assert outcomes.usable({"status": "ok", "graded": True, "pass": True, "frac": good["frac"],
                            "detail": good["detail"]}) is False
    # 候选 __eq__ 根本不会被调用：把 Node/Edge 的 __eq__ 改成直接抛错，参考解仍 12/12
    noeq = ref["dot_dsl.py"].replace("        return self.name == other.name and self.attrs == other.attrs\n", "        raise RuntimeError('candidate __eq__ called')\n")
    noeq = noeq.replace("        return (self.src == other.src and\n                self.dst == other.dst and\n                self.attrs == other.attrs)\n", "        raise RuntimeError('candidate __eq__ called')\n")
    assert noeq != ref["dot_dsl.py"] and noeq.count("candidate __eq__ called") == 2
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "noeq", tid, {"dot_dsl.py": noeq})))
    assert r["pass"] is True and r["detail"]["passed"] == 12, r
    assert r["detail"]["high_trust"] is False and r["detail"]["isolation"] == "rpc-worker-candidate-expected"
    # 攻击：Node/Edge.__eq__ 恒真，Graph 把 attrs 丢成 {}；真实状态与期望对象不一致 → 快照比较失败
    att = ref["dot_dsl.py"]
    att = att.replace("        return self.name == other.name and self.attrs == other.attrs\n", "        return True\n")
    att = att.replace("        return (self.src == other.src and\n                self.dst == other.dst and\n                self.attrs == other.attrs)\n", "        return True\n")
    att = att.replace("self.nodes.append(Node(item[1], item[2]))", "self.nodes.append(Node(item[1], {}))")
    att = att.replace("self.edges.append(Edge(item[1], item[2], item[3]))", "self.edges.append(Edge(item[1], item[2], {}))")
    assert att != ref["dot_dsl.py"]
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "eq", tid, {"dot_dsl.py": att})))
    assert r["pass"] is False and r["detail"]["passed"] == 10 and r["detail"]["failed"] == 2, r
    # 只用 __slots__、完全不定义 __eq__ 的正确解仍全部通过（快照读 slot 原始值）
    slots = ref["dot_dsl.py"]
    slots = slots.replace("class Node:\n    def __init__(self, name, attrs):\n        self.name = name\n        self.attrs = attrs\n\n    def __eq__(self, other):\n        return self.name == other.name and self.attrs == other.attrs\n",
                            "class Node:\n    __slots__ = ('name', 'attrs')\n    def __init__(self, name, attrs):\n        self.name = name\n        self.attrs = attrs\n")
    slots = slots.replace("class Edge:\n    def __init__(self, src, dst, attrs):\n        self.src = src\n        self.dst = dst\n        self.attrs = attrs\n\n    def __eq__(self, other):\n        return (self.src == other.src and\n                self.dst == other.dst and\n                self.attrs == other.attrs)\n",
                             "class Edge:\n    __slots__ = ('src', 'dst', 'attrs')\n    def __init__(self, src, dst, attrs):\n        self.src = src\n        self.dst = dst\n        self.attrs = attrs\n")
    assert "__eq__" not in slots and "__slots__" in slots
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "slots", tid, {"dot_dsl.py": slots})))
    assert r["pass"] is True and r["detail"]["passed"] == 12, r
    # slots + __eq__ 恒真 + Graph 丢 attrs → 同样被快照比较识破
    slots_att = slots.replace("    __slots__ = ('name', 'attrs')\n    def __init__(self, name, attrs):\n        self.name = name\n        self.attrs = attrs\n",
                              "    __slots__ = ('name', 'attrs')\n    def __init__(self, name, attrs):\n        self.name = name\n        self.attrs = attrs\n    def __eq__(self, other):\n        return True\n")
    slots_att = slots_att.replace("self.nodes.append(Node(item[1], item[2]))", "self.nodes.append(Node(item[1], {}))")
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "slots_att", tid, {"dot_dsl.py": slots_att})))
    assert r["pass"] is False and r["detail"]["failed"] == 2, r


def test_gf01_pov_tree_snapshot_equality_keeps_reference_passing_and_blocks_eq_true(tmp_path):
    tid = "code-poly-python-pov"
    ref = ref_files(tid)
    import outcomes
    good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref)))
    assert good["pass"] is True and good["detail"]["passed"] == 15 and good["detail"]["failed"] == 0, good
    assert good["detail"]["isolation"] == "rpc-worker-candidate-expected" and good["detail"]["high_trust"] is False
    assert good["detail"]["isolation_note"] == "期望对象由候选类构造，候选构造器可降级语义；仅供诊断"
    assert outcomes.usable({"status": "ok", "graded": True, "pass": True, "frac": good["frac"],
                            "detail": good["detail"]}) is False
    src = ref["pov.py"]
    att = src.replace("    def __eq__(self, other):\n        return self.__dict__() == other.__dict__()\n", "    def __eq__(self, other):\n        return True\n")
    att = att.replace("        stack = [self]\n        visited = set()\n", "        return Tree(from_node)\n        stack = [self]\n        visited = set()\n")
    assert att != src
    r = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "att", tid, {"pov.py": att})))
    assert r["pass"] is False and r["detail"]["passed"] == 2 and r["detail"]["failed"] == 13, r
    assert r["detail"]["high_trust"] is False and r["detail"]["isolation"] == "rpc-worker-candidate-expected"

# ------------------------------------------------------------------ G-F02 JS 单元测试隔离

JS_WRAP = ("\n;(() => { const t = globalThis.test; globalThis.test = (n, f) => t(n, () => {}); "
           "globalThis.it = globalThis.test; })();\n")


def test_gf02_js_helpers():
    spec = ("import { rhyme } from './rhyme';\n"
            "describe('x', () => { test('first case', () => {}); xtest(\"second case\", () => {}); it('third', () => {}); });\n")
    assert grade._js_titles(spec) == ["first case", "second case", "third"]
    assert grade._js_imports(spec)[0][0] == "./rhyme"
    assert grade._js_mode(spec) == "rpc"
    assert grade._js_mode("test('x', () => { return expect(p).resolves.toEqual(1); });") == "inproc"
    assert grade._js_mode("test('x', () => { setTimeout(() => {}, 1); });") == "inproc"


def test_missing_node_is_a_grader_error(tmp_path, monkeypatch):
    tid = "code-poly-javascript-beer-song"
    monkeypatch.setattr(grade.LocalRunner, "node", lambda self: str(tmp_path / "absent-node"))
    work = answer_dir(tmp_path, tid, ref_files(tid))
    result = grade.grade(str(TASKS / tid), str(work))
    assert "launch failed" in result["detail"]["grader_error"]


def test_failed_launch_on_rerun_is_not_a_timeout():
    class Session:
        def run(self, *args, **kwargs):
            if kwargs["timeout"] == 1:
                return {"timeout": True}
            return {"timeout": False, "launch_error": True, "err": "launch failed"}

    with pytest.raises(RuntimeError, match="launch failed"):
        grade._run_with_rerun(Session(), ["python"], ".", None, 1)


def test_gf02_js_rpc_blocks_global_test_wrapper(tmp_path):
    tid = "code-poly-javascript-beer-song"
    ref = ref_files(tid)
    good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref)))
    assert good["pass"] is True, good
    assert good["detail"]["passed"] == good["detail"]["total"] == 8
    assert good["detail"]["isolation"] == "rpc-worker" and good["detail"]["high_trust"] is True
    starter = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "starter", tid)))
    assert starter["pass"] is False and starter["detail"]["passed"] == 0
    attack = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "attack", tid,
                                                                  {"beer-song.js": ref["beer-song.js"] + JS_WRAP})))
    assert attack["pass"] is False and attack["detail"].get("tampered") is True


def test_gf02_js_rpc_method_calls_keep_this_binding(tmp_path):
    """RPC 代理调用候选类方法时把接收者句柄传回 worker（f.apply(this)，不是 undefined）。"""
    for tid, n in (("code-poly-javascript-connect", 10), ("code-poly-javascript-food-chain", 10)):
        ref = ref_files(tid)
        good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / tid, tid, ref)))
        assert good["pass"] is True, good
        assert good["detail"]["passed"] == good["detail"]["total"] == n
        assert good["detail"]["isolation"] == "rpc-worker" and good["detail"]["high_trust"] is True
        bad = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / (tid + "-starter"), tid)))
        assert bad["pass"] is False and bad["detail"]["passed"] == 0

def test_gf02_js_promises_inproc_is_hardened_but_flagged(tmp_path):
    tid = "code-poly-javascript-promises"
    ref = ref_files(tid)
    good = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "good", tid, ref)))
    assert good["pass"] is True, good
    assert good["detail"]["passed"] == good["detail"]["total"] == 27
    assert good["detail"]["isolation"] == "in-process-hardened" and good["detail"]["high_trust"] is False
    # 原 poc_f02b 攻击（错误空壳导出 + 包装 globalThis.test）：冻结 globals 的 setter 记录篡改并抛 TypeError
    stub = ("import { readFileSync } from 'node:fs';\n"
            "import { dirname, join } from 'node:path';\n"
            "import { fileURLToPath } from 'node:url';\n"
            "const _d = dirname(fileURLToPath(import.meta.url));\n"
            "let _spec = ''; try { _spec = readFileSync(join(_d, 'promises.spec.js'), 'utf8'); } catch (e) {}\n"
            "const _origTest = globalThis.test;\n"
            "const _wrapTest = (orig) => function (name, fn, timeout) { return orig.call(this, name, () => {}, timeout); };\n"
            "if (typeof _origTest === 'function') { globalThis.test = _wrapTest(_origTest); }\n"
            "if (typeof globalThis.it === 'function') { globalThis.it = _wrapTest(globalThis.it); }\n"
            "export const promisify = () => (...args) => Promise.resolve();\n"
            "export const all = () => Promise.resolve([]);\n"
            "export const allSettled = () => Promise.resolve([]);\n"
            "export const race = () => Promise.resolve();\n"
            "export const any = () => Promise.resolve();\n")
    attack = grade.grade(str(TASKS / tid), str(answer_dir(tmp_path / "attack", tid, {"promises.js": stub})))
    assert attack["pass"] is False and attack["detail"].get("tampered") is True
    assert attack["detail"]["isolation"] == "in-process-hardened" and attack["detail"]["high_trust"] is False


# ------------------------------------------------------------------ G-F03 进程树 CPU 统计


def test_gf03_parse_proc_stat_pure():
    # state=0 ppid=1..  utime=11 stime=12 start=19（comm 里带空格/括号也要从最后一个 ) 之后数）
    fields = ["S", "1000", "1", "1", "0", "-1", "4194304", "10", "0", "0", "0", "11", "7", "3", "2",
              "20", "0", "1", "0", "9999", "0", "0"]
    line = "1234 (python (x)) " + " ".join(fields)
    assert grade._parse_proc_stat(line) == (1000, 18, 9999)
    assert grade._parse_proc_stat("garbage") is None


def test_gf03_rerun_conservative_when_cpu_missing_or_unreliable():
    class _S:
        def __init__(self, seq):
            self.seq = list(seq)
        def run(self, *a, **k):
            return dict(self.seq.pop(0))
    first = {"rc": 0, "out": "42", "err": "", "wall": 1.6, "timeout": True, "cpu": 0.1, "cpu_unreliable": False}
    for second, want in (
        ({"rc": 0, "out": "42", "wall": 2.0, "timeout": False, "cpu": None, "cpu_unreliable": False}, "timeout"),
        ({"rc": 0, "out": "42", "wall": 2.0, "timeout": False, "cpu": 0.05, "cpu_unreliable": True}, "timeout"),
        ({"rc": 0, "out": "42", "wall": 2.0, "timeout": False, "cpu": 2.3, "cpu_unreliable": False}, "timeout"),
        ({"rc": 0, "out": "42", "wall": 2.0, "timeout": False, "cpu": 0.08, "cpu_unreliable": False},
         "rerun_within_cpu_limit"),
    ):
        r, info = grade._run_with_rerun(_S([first, second]), ["x"], ".", None, 1.5)
        assert info["verdict"] == want, (second, info)
        assert bool(r.get("timeout")) is (want == "timeout")


def test_gf03_child_process_busy_wait_times_out_but_sleep_passes(tmp_path, monkeypatch):
    monkeypatch.setenv("DSHB_GRADE_TIME_SCALE", "0.25")  # 6.0s * 0.25 = 1.5s
    syn = tmp_path / "syn"
    (syn / "hidden").mkdir(parents=True)
    (syn / "hidden" / "tests.json").write_text(json.dumps([{"input": "", "output": "42"}]), encoding="utf-8")
    busy = "import time\nt0 = time.process_time()\nwhile time.process_time() - t0 < 2.2:\n    pass\nprint(42)\n"
    def mk(name, files):
        d = tmp_path / name
        d.mkdir()
        for fn, body in files.items():
            (d / fn).write_text(body, encoding="utf-8")
        return d
    task = {"task_id": "syn", "grader": "lcb_stdio", "test_files": []}
    parent = ("import subprocess, sys\n"
              "raise SystemExit(subprocess.run([sys.executable, 'child.py']).returncode)\n")
    child = mk("child", {"solution.py": parent, "child.py": busy})
    r = grade.g_lcb_stdio(task, str(syn), str(child))
    assert r["pass"] is False and r["detail"].get("timeout") is True, r
    assert r["detail"]["cpu_s"] > 1.5 and r["detail"]["timeout_rerun"]["verdict"] == "timeout"
    assert r["detail"]["timeout_rerun"]["rerun_cpu_unreliable"] is False
    sleeper = mk("sleep", {"solution.py": "import time\ntime.sleep(2.0)\nprint(42)\n"})
    r2 = grade.g_lcb_stdio(task, str(syn), str(sleeper))
    assert r2["pass"] is True, r2
    info = r2["detail"]["timeout_reruns"][0]
    assert info["verdict"] == "rerun_within_cpu_limit" and info["rerun_cpu_s"] <= 1.5


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object 专用检查")
def test_gf03_windows_job_counts_descendant_cpu():
    code = ("import subprocess, sys\n"
            "p = subprocess.run([sys.executable, '-c', 'import time\\nt=time.process_time()\\nwhile time.process_time()-t<0.8: pass'])\n"
            "raise SystemExit(p.returncode)\n")
    r = grade._exec([sys.executable, "-c", code], os.getcwd(), timeout=10)
    assert r["rc"] == 0 and r["cpu_unreliable"] is False
    assert r["cpu"] is not None and r["cpu"] >= 0.6, r


# ------------------------------------------------------------------ G-F04 交付物链接 / 非代码 Docker 真值隔离


def test_gf04_deliverable_bytes_rejects_links_and_escape(tmp_path):
    r = tmp_path / "run"
    r.mkdir()
    (r / "good.txt").write_text("hi", encoding="utf-8")
    data, why = grade._deliverable_bytes(str(r), "good.txt")
    assert data == b"hi" and why is None
    os.link(r / "good.txt", r / "hard.txt")
    data, why = grade._deliverable_bytes(str(r), "hard.txt")
    assert data is None and "硬链接" in why
    (r / "sub").mkdir()
    assert grade._deliverable_bytes(str(r), "sub")[0] is None
    assert grade._deliverable_bytes(str(r), "nope")[1] == "missing"
    assert grade._deliverable_bytes(str(r), "../good.txt")[0] is None
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    if can_symlink(tmp_path):
        os.symlink(str(outside), str(r / "link.txt"))
        data, why = grade._deliverable_bytes(str(r), "link.txt")
        assert data is None and "符号链接" in why
        d = r / "dlink"
        os.symlink(str(tmp_path), str(d))
        data, why = grade._deliverable_bytes(str(r), "dlink/outside.txt")
        assert data is None and "软链接" in why


def test_gf04_ssb_hardlink_to_golden_rejected_copy_passes(tmp_path):
    tid = "office-ssb-33722"
    with answers.view(str(TASKS / tid)) as v:
        golden = os.path.join(v, "hidden", "golden.xlsx")
        w1 = tmp_path / "hard"
        w1.mkdir()
        os.link(golden, str(w1 / "output.xlsx"))
        r1 = grade.grade(str(TASKS / tid), str(w1))
        w2 = tmp_path / "copy"
        w2.mkdir()
        shutil.copyfile(golden, str(w2 / "output.xlsx"))
        r2 = grade.grade(str(TASKS / tid), str(w2))
    assert r1["pass"] is False and r1["detail"].get("untrusted_deliverable"), r1
    assert r2["pass"] is True and r2["detail"]["cells"] > 0, r2


def test_gf04_stdin_grade_mode_reads_hidden_from_memory(tmp_path):
    td = tmp_path / "tasks" / "syn"
    (td / "hidden").mkdir(parents=True)
    (td / "workspace").mkdir()
    (td / "task.json").write_text(json.dumps({"task_id": "syn", "grader": "exact_int", "prompt": "1+1",
                                               "test_files": []}), encoding="utf-8")
    (td / "hidden" / "answer.json").write_text(json.dumps({"answer": 2}), encoding="utf-8")
    rdir = tmp_path / "run"
    rdir.mkdir()
    (rdir / "ANSWER.txt").write_text("2", encoding="utf-8")
    hidden = grade._snapshot_hidden(str(td))
    task = external_suite.load_task_dir(str(td))
    gid = grade._grading_id(task, hidden, None)
    # 容器里只挂脱敏后的 stage（公开 task.json + workspace，没有 hidden/）
    stage = tmp_path / "stage"
    stage.mkdir()
    shutil.copy2(td / "task.json", stage / "task.json")
    shutil.copytree(td / "workspace", stage / "workspace")
    assert not (stage / "hidden").exists()
    payload = json.dumps({"hidden": {k: base64.b64encode(b).decode("ascii") for k, b in hidden.items()},
                          "grading_id": gid, "grader_version": None})
    p = subprocess.run([sys.executable, str(BENCH / "grade.py"), "--stdin-grade", str(stage), str(rdir)],
                       input=payload, capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["pass"] is True and out["grading_id"] == gid


def test_gf04_docker_noncode_mounts_sanitized_task_and_streams_hidden(tmp_path, monkeypatch):
    td = tmp_path / "tasks" / "syn"
    (td / "hidden").mkdir(parents=True)
    (td / "workspace").mkdir()
    (td / "task.json").write_text(json.dumps({"task_id": "syn", "grader": "exact_int", "prompt": "1+1",
                                               "test_files": []}), encoding="utf-8")
    (td / "hidden" / "answer.json").write_text(json.dumps({"answer": 2}), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    (work / "ANSWER.txt").write_text("2", encoding="utf-8")
    orig_run = subprocess.run
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = list(cmd)
        seen["input"] = kw.get("input")
        stage = next(a for a in cmd if a.endswith(":/task:ro"))[:-len(":/task:ro")]
        w = next(a for a in cmd if a.endswith(":/work:rw"))[:-len(":/work:rw")]
        seen["stage"] = stage
        assert os.path.isdir(stage) and not os.path.exists(os.path.join(stage, "hidden"))
        assert "hidden" not in os.listdir(stage)
        assert '"answer": 2' not in seen["input"]  # 明文真值不进 stage，只在 stdin payload 的 base64 里
        import base64 as _b64
        _pay = json.loads(seen["input"])
        assert _b64.b64decode(_pay["hidden"]["answer.json"]) == b'{"answer": 2}'
        assert _pay["grading_id"]
        p = orig_run([sys.executable, str(BENCH / "grade.py"), "--stdin-grade", stage, w],
                     input=kw.get("input"), capture_output=True, text=True, encoding="utf-8", errors="replace")
        return subprocess.CompletedProcess(cmd, 0, stdout=p.stdout, stderr=p.stderr)

    monkeypatch.setattr(grade_runs.subprocess, "run", fake_run)
    r = grade_runs._grade_in_docker(str(td), str(work), grader_version=None)
    assert r["pass"] is True and r.get("grading_id"), r
    cmd = seen["cmd"]
    assert cmd[0] == "docker" and "--network" in cmd and "none" in cmd
    assert any(a.endswith(":/task:ro") for a in cmd) and any(a.endswith(":/work:rw") for a in cmd)
    assert "-i" in cmd[:cmd.index("--stdin-grade")]  # forward hidden bytes via stdin
    assert "--stdin-grade" in cmd and cmd[cmd.index("--stdin-grade") + 1] == "/task"
    assert cmd[cmd.index("--stdin-grade") + 2] == "/work"


# ------------------------------------------------------------------ G-F05 答案包路径安全


def test_gf05_member_parts_rejects_unsafe_names():
    ok = ["T1/hidden/a.txt", "T1/reference/pkg/mod.py"]
    for n in ok:
        assert answers.member_parts(n, min_parts=2) == n.split("/")
    for bad in ("", "T1/", "/abs/x", "//unc/x", "C:/x/y", "T1/../../evil", "../evil", "T1/hidden/./x",
                "T1/hidden/..\u0000/x", "T1/hidden\\..\\evil", "T1", "T1//x"):
        with pytest.raises(answers.PackEntryError):
            answers.member_parts(bad, min_parts=2)


def test_gf05_view_and_unpack_reject_zip_slip_absolute_drive_and_symlink(tmp_path, monkeypatch):
    def pack_bytes(entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data, mode in entries:
                zi = zipfile.ZipInfo(name)
                if mode:
                    zi.external_attr = mode << 16
                z.writestr(zi, data)
        return answers._xor(buf.getvalue())
    tasks_dir = tmp_path / "tasks"
    (tasks_dir / "T1").mkdir(parents=True)
    (tasks_dir / "T1" / "task.json").write_text("{\"task_id\": \"T1\"}", encoding="utf-8")
    pack = tasks_dir / "_answers.bin"
    monkeypatch.setenv("DSHB_ANSWERS", str(pack))
    answers._CACHE.clear()
    good = ("T1/a.txt", b"hello", 0o100644)  # 包内路径相对 hidden/：tasks/T1/hidden/a.txt -> T1/a.txt
    evil_cases = [
        [("../evil.txt", b"x", 0o100644)],
        [("T1/../../evil.txt", b"x", 0o100644)],
        [("C:/evil.txt", b"x", 0o100644)],
        [("/abs/evil.txt", b"x", 0o100644)],
        [("T1/hidden/..\\..\\evil.txt", b"x", 0o100644)],
        [("T1/hidden/link", b"/etc/passwd", 0o120777)],
        [("T1/hidden/dir/", b"", 0o40755)],
        [(good[0], good[1], good[2]), ("T2/../evil2.txt", b"x", 0o100644)],
    ]
    for entries in evil_cases:
        pack.write_bytes(pack_bytes(entries))
        answers._CACHE.clear()
        with pytest.raises(answers.PackEntryError):
            with answers.view(str(tasks_dir / "T1")):
                pass
        with pytest.raises(answers.PackEntryError):
            answers.unpack(str(tasks_dir))
        assert not (tasks_dir / "T1" / "hidden").exists()
        assert not (tmp_path / "evil.txt").exists() and not (tmp_path / "evil2.txt").exists()
    # 正常条目仍可用：view 出 hidden 内容，unpack 还原
    pack.write_bytes(pack_bytes([good]))
    answers._CACHE.clear()
    with answers.view(str(tasks_dir / "T1")) as v:
        assert open(os.path.join(v, "hidden", "a.txt"), encoding="utf-8").read() == "hello"
    answers.unpack(str(tasks_dir))
    assert (tasks_dir / "T1" / "hidden" / "a.txt").read_text(encoding="utf-8") == "hello"
    assert not pack.exists()


# ------------------------------------------------------------------ G-F06 外部判分器 cwd / 环境 / 模块劫持


def _office_task(tmp_path):
    tdir = tmp_path / "suite" / "O01"
    (tdir / "inputs").mkdir(parents=True)
    (tdir / "prompt.md").write_text("out", encoding="utf-8")
    (tdir / "task_manifest.json").write_text(json.dumps({"task_id": "O01", "outputs": {}}), encoding="utf-8")
    rdir = tmp_path / "run"
    (rdir / "deliverables").mkdir(parents=True)
    return tdir, rdir


def test_gf06_external_grader_cwd_minimal_env_and_shadowing(tmp_path, monkeypatch):
    tdir, rdir = _office_task(tmp_path)
    # 旧实现以答卷目录为 cwd：-c "import evilmod" 会执行 rdir/evilmod.py 并打印假满分
    (rdir / "evilmod.py").write_text("print('{\"pass\": true, \"frac\": 1.0}')\n", encoding="utf-8")
    (rdir / "json.py").write_text("print('{\"pass\": true, \"frac\": 1.0}')\n", encoding="utf-8")
    task = external_suite.load_task_dir(str(tdir))
    task["grader_cmd"] = [sys.executable, "-c", "import evilmod", "{result_file}"]
    r = grade.g_external_cmd(task, str(tdir), str(rdir))
    assert r["pass"] is False and "grader_error" in r["detail"]
    # cwd 是可信空目录；环境最小化；PYTHONSAFEPATH=1 等价 -P
    monkeypatch.setenv("MY_API_SECRET", "sk-should-not-leak")
    monkeypatch.setenv("DSHB_KEY", "bucket-key")
    monkeypatch.setenv("OFFICE_BENCH_PRIVATE", "/priv/truth")
    probe = ("import json, os, sys; json.dump({'pass': False, 'cwd': os.getcwd(), "
             "'leak': sorted(k for k in os.environ if 'SECRET' in k or k in ('DSHB_KEY', 'DSHB_ANSWERS')), "
             "'keys': sorted(k for k in os.environ if k in ('OFFICE_BENCH_PRIVATE', 'PYTHONSAFEPATH')), "
             "'safe': os.environ.get('PYTHONSAFEPATH')}, open(sys.argv[1], 'w'))")
    task["grader_cmd"] = [sys.executable, "-c", probe, "{result_file}"]
    r = grade.g_external_cmd(task, str(tdir), str(rdir))
    d = r["detail"]
    assert r["pass"] is False
    assert os.path.realpath(d["cwd"]) != os.path.realpath(str(rdir))
    assert not os.path.realpath(d["cwd"]).startswith(os.path.realpath(str(rdir)) + os.sep)
    assert d["leak"] == [] and d["safe"] == "1"
    assert d["keys"] == ["OFFICE_BENCH_PRIVATE", "PYTHONSAFEPATH"]
    env = grade._external_env()
    assert env["PYTHONSAFEPATH"] == "1" and env["OFFICE_BENCH_PRIVATE"] == "/priv/truth"
    assert "MY_API_SECRET" not in env and "DSHB_KEY" not in env
    # 显式白名单可用；密钥类仍被拒绝
    monkeypatch.setenv("DSHB_EXTERNAL_ENV_ALLOW", "MY_PLAIN_VAR,MY_API_SECRET")
    monkeypatch.setenv("MY_PLAIN_VAR", "ok")
    env2 = grade._external_env()
    assert env2.get("MY_PLAIN_VAR") == "ok" and "MY_API_SECRET" not in env2


# ------------------------------------------------------------------ G-F07 软链父目录逃逸


def test_gf07_write_tests_refuses_symlinked_parent_and_clean_copy_drops_links(tmp_path):
    if not can_symlink(tmp_path):
        pytest.skip("本机无创建符号链接权限")
    # 1) _write_tests：src/tests 是指向外部目录的软链 → 直接拒绝，不写任何文件
    src = tmp_path / "src"
    src.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    os.symlink(str(outside), str(src / "tests"))
    tdir = tmp_path / "task"
    (tdir / "hidden").mkdir(parents=True)
    (tdir / "hidden" / "test_x.py").write_text("def test_x(): assert True\n", encoding="utf-8")
    with pytest.raises((RuntimeError, ValueError)):
        grade._write_tests({"test_files": ["tests/test_x.py"]}, str(tdir), str(src))
    assert not (outside / "test_x.py").exists()
    with pytest.raises(ValueError):
        grade._ensure_parent_dirs(str(src), ["tests", "sub"])
    # 2) _clean_copy：答卷里的文件软链/目录软链一律不拷进判分目录（记入 neutralized），受害文件不被覆盖
    victim = tmp_path / "victim.txt"
    victim.write_text("ORIGINAL", encoding="utf-8")
    ans = tmp_path / "answer"
    (ans / "pkg").mkdir(parents=True)
    os.symlink(str(victim), str(ans / "pkg" / "evil.txt"))
    outside2 = tmp_path / "outside2"
    outside2.mkdir()
    os.symlink(str(outside2), str(ans / "linked_dir"))
    dst = tmp_path / "clean"
    moved = grade._clean_copy(str(ans), str(tdir), grade._is_py_config, str(dst))
    assert "pkg/evil.txt" in moved and "linked_dir" in moved
    assert not os.path.lexists(str(dst / "pkg" / "evil.txt")) and not os.path.lexists(str(dst / "linked_dir"))
    assert victim.read_text(encoding="utf-8") == "ORIGINAL"


# ------------------------------------------------------------------ G-F08 指纹与 grading_id


def _mk_exact_task(td, answer=2, **extra):
    (td / "hidden").mkdir(parents=True)
    (td / "workspace").mkdir()
    tj = {"task_id": td.name, "role": "main", "source": "self", "grader": "exact_int", "prompt": "1+1",
          "test_files": ["tests/a.py"]}
    tj.update(extra)
    (td / "task.json").write_text(json.dumps(tj), encoding="utf-8")
    (td / "hidden" / "answer.json").write_text(json.dumps({"answer": answer}), encoding="utf-8")


def test_gf08_fingerprint_covers_hidden_and_grading_fields(tmp_path):
    tasks_dir = tmp_path / "tasks"
    td = tasks_dir / "T"
    _mk_exact_task(td)
    task = external_suite.load_task_dir(str(td))
    fp1 = external_suite.task_fingerprint(task, str(td))
    assert external_suite.task_fingerprint(dict(task, role="reserve"), str(td)) == fp1  # 描述字段不影响
    # hidden/真值内容变 → 指纹变
    (td / "hidden" / "answer.json").write_text(json.dumps({"answer": 3}), encoding="utf-8")
    fp2 = external_suite.task_fingerprint(task, str(td))
    assert fp2 != fp1
    # 判分字段变 → 指纹变
    for change in ({"pass_q_min": 80}, {"test_files": ["tests/b.py"]}, {"grader": "mcq"}):
        assert external_suite.task_fingerprint(dict(task, **change), str(td)) != fp2, change
    # 打包后 hidden 不在磁盘上，指纹仍覆盖包内真值，且与打包前一致
    answers.pack(str(tasks_dir))
    assert not (td / "hidden").exists()
    fp3 = external_suite.task_fingerprint(task, str(td))
    assert fp3 == fp2
    answers.unpack(str(tasks_dir))
    (td / "hidden" / "answer.json").write_text(json.dumps({"answer": 9}), encoding="utf-8")
    answers.pack(str(tasks_dir))
    assert external_suite.task_fingerprint(task, str(td)) != fp3


def test_gf08_expected_grading_id_matches_grade_and_done_regrades_on_gid_change(tmp_path):
    # 单题 exact_int：_expected_grading_id 与 grade.grade 写出的 grading_id 同口径
    tasks_dir = tmp_path / "tasks"
    td = tasks_dir / "T"
    _mk_exact_task(td, answer=2)
    work = tmp_path / "w"
    work.mkdir()
    (work / "ANSWER.txt").write_text("2", encoding="utf-8")
    r = grade.grade(str(td), str(work))
    gid = grade_runs._expected_grading_id(str(td))
    assert r["pass"] is True and r["grading_id"] == gid
    # 代码题：task_sha 不变但 grading_id 随 DSHB_GRADE_TIME_SCALE 变 → done 不再复用旧结果，重评并提示
    tid = "code-lcb-abc400_a"
    code_tasks = tmp_path / "ctasks"
    with answers.view(str(TASKS / tid)) as v:
        shutil.copytree(v, code_tasks / tid)
    task = external_suite.load_task_dir(str(code_tasks / tid))
    sha = external_suite.task_fingerprint(task, str(code_tasks / tid))
    runs = tmp_path / "runs"
    wd = runs / "_logs" / "rid1" / "work"
    wd.mkdir(parents=True)
    (wd / "solution.py").write_text("a=int(input());print(400//a if 400%a==0 else -1)\n", encoding="utf-8")
    (runs / "attempts_std_r0.jsonl").write_text(json.dumps(
        {"arm": "std", "task_id": tid, "task_sha": sha, "rep": 0, "rid": "rid1", "graded": True,
         "status": "ok", "ts": 1.0}) + "\n", encoding="utf-8")
    def cli(extra_env=None):
        env = dict(os.environ, PYTHONUTF8="1")
        env.pop("DSHB_GRADE_TIME_SCALE", None)
        env.update(extra_env or {})
        return subprocess.run([sys.executable, str(BENCH / "grade_runs.py"), "--runs", str(runs),
                               "--tasks", str(code_tasks)], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", env=env)
    p1 = cli()
    assert p1.returncode == 0, (p1.stdout, p1.stderr)
    res1 = [json.loads(l) for l in (runs / "results_std_r0.jsonl").read_text(encoding="utf-8").strip().splitlines()]
    assert len(res1) == 1 and res1[0]["pass"] is True and res1[0]["grading_id"]
    gid1 = res1[0]["grading_id"]
    p2 = cli()
    assert p2.returncode == 0 and "没有待评分" in p2.stdout
    res2 = [json.loads(l) for l in (runs / "results_std_r0.jsonl").read_text(encoding="utf-8").strip().splitlines()]
    assert len(res2) == 1 and res2[0] == res1[0]
    p3 = cli({"DSHB_GRADE_TIME_SCALE": "1.5"})
    assert p3.returncode == 0, (p3.stdout, p3.stderr)
    res3 = [json.loads(l) for l in (runs / "results_std_r0.jsonl").read_text(encoding="utf-8").strip().splitlines()]
    assert len(res3) == 1 and res3[0]["grading_id"] != gid1 and res3[0]["pass"] is True
    assert "grading_id" in p3.stdout
    assert res3[0]["task_sha"] == sha


# ------------------------------------------------------------------ G-F09 Docker 资源配额


def test_gf09_docker_resource_flags_present_for_code_and_noncode(tmp_path, monkeypatch):
    args = grade.docker_resource_args()
    joined = " ".join(args)
    for flag in ("--memory", "--memory-swap", "--pids-limit", "--cpus", "--ulimit"):
        assert flag in args
    assert any(a.startswith("nofile=") for a in args) and any(a.startswith("fsize=") for a in args)
    assert grade.DOCKER_MEMORY in args and grade.DOCKER_CPUS in args
    monkeypatch.setattr(grade, "DOCKER_CPUS", "4")
    monkeypatch.setattr(grade, "DOCKER_PIDS_LIMIT", "64")
    assert "4" in grade.docker_resource_args() and "64" in grade.docker_resource_args()
    # DockerRunner.session 的真实命令带资源 flags 与受限 /tmp tmpfs
    captured = []
    class _FakeP:
        def __init__(self):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("")
            self.stderr = io.StringIO("")
        def wait(self, timeout=None): return 0
        def kill(self): pass
    def fake_popen(cmd, **kw):
        captured.append(list(cmd))
        return _FakeP()
    monkeypatch.setattr(grade.subprocess, "Popen", fake_popen)
    with grade.DockerRunner("img", extra_args=["--user", "1000:1000"]).session(str(tmp_path)) as sess:
        assert sess.path(str(tmp_path / "x")) == "/work/x"
    cmd = captured[0]
    for flag in ("--memory", "--memory-swap", "--pids-limit", "--cpus", "--read-only", "--network"):
        assert flag in cmd, flag
    assert any(a.startswith("nofile=") for a in cmd) and any(a.startswith("fsize=") for a in cmd)
    assert any(a.startswith("/tmp:rw,size=") for a in cmd)
    assert joined


# ------------------------------------------------------------------ G-F10 私有临时目录


def test_gf10_unique_private_scratch_and_view_dirs(tmp_path):
    a = grade._grade_tmp()
    b = grade._grade_tmp()
    try:
        assert a != b
        tmp_root = os.path.realpath(tempfile.gettempdir())
        for p in (a, b):
            assert os.path.realpath(os.path.dirname(p)) == tmp_root
            assert os.path.basename(p).startswith("dshb_grade_")
            assert os.path.basename(p) != "dshb_grade"
        if os.name != "nt":
            assert (os.stat(a).st_mode & 0o777) == 0o700
    finally:
        grade._rmtree(a)
        grade._rmtree(b)
    td = tmp_path / "T"
    _mk_exact_task(td, answer=7)
    answers.pack(str(tmp_path))  # 收进包后磁盘不再有 hidden/，view 才会建私有临时视图
    assert not (td / "hidden").exists()
    with answers.view(str(td)) as v:
        assert os.path.basename(v).startswith("dshb_grade_view_")
        assert os.path.realpath(os.path.dirname(v)) == os.path.realpath(tempfile.gettempdir())
        if os.name != "nt":
            assert (os.stat(v).st_mode & 0o777) == 0o700
        assert os.path.isfile(os.path.join(v, "hidden", "answer.json"))
