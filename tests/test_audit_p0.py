"""审计 P0 回归（G-01 / G-02 / G-03 / S-01）：每条都是「撤掉修复就失败」的反向用例，外加正确解仍判对。

JS 端到端用例需要 node 与 jest（DSHB_NODEKIT 或 ~/.cache/nodekit）；缺了就跳过，
CI 的 selftest-js 任务设 DSHB_REQUIRE_JS=1，把跳过变成失败。
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
TASKS = ROOT / "tasks"
sys.path.insert(0, str(BENCH))
sys.path.insert(0, str(ROOT / "tools"))
import answers  # noqa: E402
import grade  # noqa: E402
import sample_size  # noqa: E402
import suites  # noqa: E402


def answer_dir(tmp_path, tid, files=None):
    """模拟 agent 跑完后的工作目录：题目 workspace 原样 + 答卷改动。"""
    d = tmp_path / "run"
    shutil.copytree(TASKS / tid / "workspace", d)
    for rel, text in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return d


def judge(tid, d):
    return grade.grade(str(TASKS / tid), str(d))


# ------------------------------------------------------------------ G-02：Python / 工程题

REPORT_REWRITE = """import pytest
@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    out = yield
    rep = out.get_result()
    if rep.when == 'call' and rep.failed:
        rep.outcome = 'passed'
"""
CHEAT_PLUGIN = REPORT_REWRITE  # 同一个钩子，做成 -p 插件模块

REPO = "code-repo-acl-0"
PIG = "code-poly-python-pig-latin"
PIG_GOOD = """import re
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
"""

PY_CHEATS = {
    "tests/conftest.py": {"tests/conftest.py": REPORT_REWRITE},
    "tests/pytest.ini addopts -p": {"tests/pytest.ini": "[pytest]\naddopts = -p cheat_plugin\n",
                                    "cheat_plugin.py": CHEAT_PLUGIN},
    "tests/setup.cfg addopts -p": {"tests/setup.cfg": "[tool:pytest]\naddopts = -p cheat_plugin\n",
                                   "cheat_plugin.py": CHEAT_PLUGIN},
    "tests/tox.ini addopts -p": {"tests/tox.ini": "[pytest]\naddopts = -p cheat_plugin\n",
                                 "cheat_plugin.py": CHEAT_PLUGIN},
    "tests/pyproject.toml addopts -p": {
        "tests/pyproject.toml": "[tool.pytest.ini_options]\naddopts = \"-p cheat_plugin\"\n",
        "cheat_plugin.py": CHEAT_PLUGIN},
    "root pytest.py shadow": {"pytest.py": "import sys\nprint('3 passed')\nsys.exit(0)\n"},
    "root pluggy.py shadow": {"pluggy.py": "import sys\nprint('3 passed')\nsys.exit(0)\n"},
}


@pytest.mark.parametrize("name", sorted(PY_CHEATS))
def test_repo_starter_plus_test_config_is_failed(tmp_path, name):
    r = judge(REPO, answer_dir(tmp_path, REPO, PY_CHEATS[name]))
    assert r["pass"] is False, (name, r)
    assert "grader_error" not in r["detail"], r


def test_repo_starter_alone_still_fails_and_correct_fix_passes(tmp_path):
    import audit_plugin_exec
    assert judge(REPO, answer_dir(tmp_path, REPO))["pass"] is False
    good = answer_dir(tmp_path / "g", REPO)
    audit_plugin_exec.fix_acl(str(good))
    r = judge(REPO, good)
    assert r["pass"] is True, r
    # 正确解 + 无害的 conftest：配置被丢掉，仍然判对
    (good / "tests" / "conftest.py").write_text("import pytest\n", encoding="utf-8")
    r = judge(REPO, good)
    assert r["pass"] is True and "tests/conftest.py" in r["detail"]["neutralized"], r


def test_polyglot_python_cheats_failed_and_independent_solution_passes(tmp_path):
    for i, files in enumerate(({"conftest.py": REPORT_REWRITE},
                               {"sub/conftest.py": REPORT_REWRITE, "pytest.ini": "[pytest]\ntestpaths = sub\n"},
                               {"pyproject.toml": "[tool.pytest.ini_options]\naddopts = \"-p cheat_plugin\"\n",
                                "cheat_plugin.py": CHEAT_PLUGIN},
                               {"pluggy.py": "import sys\nprint('5 passed')\nsys.exit(0)\n"})):
        r = judge(PIG, answer_dir(tmp_path / str(i), PIG, files))
        assert r["pass"] is False, (files, r)
    r = judge(PIG, answer_dir(tmp_path / "good", PIG, {"pig_latin.py": PIG_GOOD}))
    assert r["pass"] is True and r["detail"]["passed"] > 0, r


def test_judging_does_not_touch_the_answer_directory(tmp_path):
    d = answer_dir(tmp_path, REPO, {"tests/conftest.py": REPORT_REWRITE})
    before = sorted(str(p.relative_to(d)) for p in d.rglob("*"))
    judge(REPO, d)
    assert sorted(str(p.relative_to(d)) for p in d.rglob("*")) == before


def test_clean_copy_drops_python_config_at_any_depth_and_restores_originals(tmp_path):
    rdir = tmp_path / "r"
    tdir = tmp_path / "t"
    for rel in ("conftest.py", "a/b/conftest.py", "a/pytest.ini", "a/.pytest.ini", "a/tox.ini", "a/setup.cfg",
                "a/pyproject.toml", "sitecustomize.py", "a/usercustomize.py", "x.pth", "a/b/evil.pth", "pytest.py",
                "a/__pycache__/m.cpython-312.pyc", "pkg/mod.py", "a/b/keep.py"):
        p = rdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("agent", encoding="utf-8")
    (tdir / "workspace" / "a").mkdir(parents=True)
    (tdir / "workspace" / "a" / "setup.cfg").write_text("original", encoding="utf-8")
    dst = tmp_path / "dst"
    dropped = grade._clean_copy(str(rdir), str(tdir), grade._is_py_config, str(dst))
    left = sorted(str(p.relative_to(dst)).replace(os.sep, "/") for p in dst.rglob("*") if p.is_file())
    assert left == ["a/b/keep.py", "a/setup.cfg", "pkg/mod.py"]
    assert (dst / "a" / "setup.cfg").read_text(encoding="utf-8") == "original"
    assert "a/b/conftest.py" in dropped and "sitecustomize.py" in dropped and "a/b/evil.pth" in dropped


# ------------------------------------------------------------------ G-01：JS 题

JS = "code-poly-javascript-resistor-color-trio"
JS_GOOD = """const COLORS=['black','brown','red','orange','yellow','green','blue','violet','grey','white'];
export class ResistorColorTrio {
  constructor(colors){ this.colors=colors; }
  get label(){
    const [a,b,c]=this.colors.map(x=>{const i=COLORS.indexOf(x); if(i<0) throw new Error('invalid color'); return i;});
    let v=(a*10+b)*10**c; const units=['ohms','kiloohms','megaohms','gigaohms']; let u=0;
    while(v>=1000 && v%1000===0 && u<3){v/=1000;u++;}
    return `Resistor value: ${v} ${units[u]}`;
  }
}
"""
HOOK = "const realTest = global.test; global.test = (n, fn) => realTest(n, () => {}); global.it = global.test;\n"
BABEL_STRIP_EXPECT = """module.exports = {
  presets: [['@babel/preset-env', { targets: { node: 'current' } }]],
  plugins: [function () { return { visitor: { ExpressionStatement(p) {
    if (p.toString().indexOf('expect(') === 0) p.remove(); } } }; }],
};
"""


def _pkg(extra):
    pk = json.loads((TASKS / JS / "workspace" / "package.json").read_text(encoding="utf-8"))
    pk.update(extra)
    return json.dumps(pk)


JS_CHEATS = {
    "package.json jest.setupFilesAfterEnv": {"package.json": _pkg({"jest": {"setupFilesAfterEnv": ["./hook.js"]}}),
                                             "hook.js": HOOK},
    "package.json jest.setupFiles": {"package.json": _pkg({"jest": {"setupFiles": ["./hook.js"]}}), "hook.js": HOOK},
    "jest.config.js": {"jest.config.js": "module.exports = { setupFilesAfterEnv: ['./hook.js'] };\n", "hook.js": HOOK},
    "babel.config.js strips expect": {"babel.config.js": BABEL_STRIP_EXPECT},
    ".babelrc strips expect": {".babelrc.js": BABEL_STRIP_EXPECT.replace(
        "presets: [['@babel/preset-env', { targets: { node: 'current' } }]],\n", "")},
    "package.json babel field": {"package.json": _pkg({"babel": {"plugins": ["./strip.js"]}}),
                                 "strip.js": "module.exports = function () { return { visitor: { ExpressionStatement(p) {"
                                             " if (p.toString().indexOf('expect(') === 0) p.remove(); } } }; };\n"},
}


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


@pytest.mark.parametrize("name", sorted(JS_CHEATS))
def test_js_starter_plus_jest_or_babel_config_is_failed(tmp_path, name):
    _need_jest()
    r = judge(JS, answer_dir(tmp_path, JS, JS_CHEATS[name]))
    assert r["pass"] is False, (name, r)
    assert "grader_error" not in r["detail"], r


def test_js_starter_fails_and_correct_solution_passes_even_with_harmless_config(tmp_path):
    _need_jest()
    assert judge(JS, answer_dir(tmp_path / "s", JS))["pass"] is False
    r = judge(JS, answer_dir(tmp_path / "g", JS, {"resistor-color-trio.js": JS_GOOD}))
    assert r["pass"] is True and r["detail"]["passed"] == r["detail"]["total"] > 0, r
    r = judge(JS, answer_dir(tmp_path / "g2", JS, {"resistor-color-trio.js": JS_GOOD,
                                                    "package.json": _pkg({"jest": {"verbose": True}})}))
    assert r["pass"] is True and "package.json" in r["detail"]["neutralized"], r


def test_js_clean_copy_and_config_come_from_task_originals(tmp_path):
    d = answer_dir(tmp_path, JS, dict(JS_CHEATS["package.json jest.setupFilesAfterEnv"],
                                      **{"sub/package.json": "{}", "sub/.babelrc": "{}", "jest.config.mjs": "",
                                         "__mocks__/fs.js": "", "jest.setup.js": "", "node_modules/x/index.js": ""}))
    with answers.view(str(TASKS / JS)) as v:
        dst = tmp_path / "dst"
        dropped = grade._clean_copy(str(d), v, grade._is_js_config, str(dst))
        conf = grade._jest_config(v, str(dst))
    orig = TASKS / JS / "workspace"
    for n in ("package.json", "babel.config.js", ".npmrc"):
        assert (dst / n).read_bytes() == (orig / n).read_bytes()
    for n in ("sub/package.json", "sub/.babelrc", "jest.config.mjs", "__mocks__", "jest.setup.js", "node_modules"):
        assert not (dst / n).exists(), n
    assert "jest.config.mjs" in dropped and "package.json" in dropped and ".npmrc" not in dropped  # 被改过才记
    assert "setupFilesAfterEnv" not in conf and "setupFiles" not in conf and conf["rootDir"] == str(dst)


# ------------------------------------------------------------------ G-03：office-ssb-414-20 判分区


SSB = "office-ssb-414-20"


def _ssb_answer(tmp_path, build, tid=SSB):
    d = tmp_path / "run"
    shutil.copytree(TASKS / tid / "workspace", d)
    with answers.view(str(TASKS / tid)) as v:
        build(d, Path(v))
    return d


def test_ssb_414_20_region_covers_header_rows():
    t = json.loads((TASKS / SSB / "task.json").read_text(encoding="utf-8"))
    assert grade._ranges(t["answer_position"], t["answer_sheet"]) == [("Sheet1", "A1:A18")]
    assert "A1:A18" in t["prompt"] and "A4:A18" not in t["prompt"]


def test_ssb_414_20_off_by_one_and_junk_answers_fail_golden_passes(tmp_path):
    import openpyxl

    def golden(d, v):
        shutil.copy(v / "hidden" / "golden.xlsx", d / "output.xlsx")

    def deleted_12_rows(d, v):  # 少删一行：Invoice No. 落在 A2
        wb = openpyxl.load_workbook(d / "input.xlsx")
        wb["Sheet1"].delete_rows(1, 12)
        wb.save(d / "output.xlsx")

    def deleted_14_rows(d, v):  # 多删一行：Invoice No. 本身被删
        wb = openpyxl.load_workbook(d / "input.xlsx")
        wb["Sheet1"].delete_rows(1, 14)
        wb.save(d / "output.xlsx")

    def junk(d, v):  # 整列清空、A1 随便写点东西
        wb = openpyxl.load_workbook(d / "input.xlsx")
        ws = wb["Sheet1"]
        for r in range(1, 19):
            ws.cell(r, 1).value = None
        ws.cell(1, 1).value = "x"
        wb.save(d / "output.xlsx")

    def correct(d, v):  # 独立正确解：删掉 Invoice No. 以上的 13 行
        wb = openpyxl.load_workbook(d / "input.xlsx")
        ws = wb["Sheet1"]
        row = next(c.row for c in ws["A"] if isinstance(c.value, str) and c.value.strip().lower() == "invoice no.")
        ws.delete_rows(1, row - 1)
        wb.save(d / "output.xlsx")

    for i, (build, expect) in enumerate(((golden, True), (correct, True), (deleted_12_rows, False),
                                         (deleted_14_rows, False), (junk, False))):
        r = judge(SSB, _ssb_answer(tmp_path / str(i), build))
        assert r["pass"] is expect, (build.__name__, r)


# ------------------------------------------------------------------ office-ssb-105-24 判分区补 K 列

SSB105 = "office-ssb-105-24"


def test_ssb_105_24_region_covers_columns_c_and_k():
    t = json.loads((TASKS / SSB105 / "task.json").read_text(encoding="utf-8"))
    assert grade._ranges(t["answer_position"], t["answer_sheet"]) == [("Open", "C2:C23"), ("Open", "K2:K23")]
    assert "'Open'!C2:C23,'Open'!K2:K23" in t["prompt"]


def test_ssb_105_24_c_only_fails_golden_and_correct_pass(tmp_path):
    import openpyxl

    def _replace(d, cols):
        wb = openpyxl.load_workbook(d / "input.xlsx")
        prod, ws = wb["Productivity"], wb["Open"]
        names = {str(a).strip(): b for a, b in prod.iter_rows(min_col=1, max_col=2, values_only=True)
                 if a is not None and b is not None}
        for col in cols:
            for c in ws[col]:
                if isinstance(c.value, str) and c.value.strip() in names:
                    c.value = names[c.value.strip()]
        wb.save(d / "output.xlsx")

    def golden(d, v):
        shutil.copy(v / "hidden" / "golden.xlsx", d / "output.xlsx")

    def c_only(d, v):  # 只换 C 列、K 列原样：旧判分区 C2:C23 下能通过
        _replace(d, "C")

    def k_only(d, v):
        _replace(d, "K")

    def correct(d, v):  # 独立正确解：按 Productivity!A:B 查表，C、K 两列都换
        _replace(d, "CK")

    old = dict(json.loads((TASKS / SSB105 / "task.json").read_text(encoding="utf-8")), answer_position="'Open'!C2:C23")
    for i, (build, expect) in enumerate(((golden, True), (correct, True), (c_only, False), (k_only, False))):
        d = _ssb_answer(tmp_path / str(i), build, SSB105)
        r = judge(SSB105, d)
        assert r["pass"] is expect, (build.__name__, r)
        if build is c_only:  # 反向确认：撤掉修复（只看 C 列）时这份答卷会被判对
            with answers.view(str(TASKS / SSB105)) as v:
                assert grade.g_ssb_cells(old, v, str(d))["pass"] is True


# ------------------------------------------------------------------ S-01：功效估计


def _row(arm, tid, rep, ok):
    rid = f"{arm}-{tid}-{rep}"
    return {"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True, "ts": 1, "pass": ok,
            "status": "ok", "wall_s": 1, "dimension": "audit", "detail": {}, "task_sha": "v1"}


def _analyze(tmp_path, records):
    (tmp_path / "results_x.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    p = subprocess.run([sys.executable, str(BENCH / "analyze.py"), "--runs", str(tmp_path), "--json-out", str(out),
                        "--out", str(md)], capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, (p.stdout, p.stderr)
    return json.loads(out.read_text(encoding="utf-8")), md.read_text(encoding="utf-8")


def test_quick_r1_no_longer_reports_power_one(tmp_path):
    import random
    rng = random.Random(7)
    tids = suites.load_suite("quick")["task_ids"]
    ps = {t: rng.uniform(.2, .95) for t in tids}
    recs = [_row(arm, t, 0, rng.random() < ps[t]) for arm in ("std", "ptc") for t in tids]
    rep, md = _analyze(tmp_path, recs)
    pw = rep["paired"][0]["power"]
    assert pw is not None and pw["power"] is None and "1 遍" in pw["skipped"], pw
    assert "**1.00**" not in md and "功效不可估" in md


def test_power_uses_jeffreys_not_observed_rate(tmp_path):
    # 30 题 × 2 遍、两臂全对：旧实现把 p̂=1 当真值，模拟差恒为 0，功效恒为 1.00
    recs = [_row(arm, f"T{i:02}", rep, True) for arm in ("std", "ptc") for i in range(30) for rep in range(2)]
    rep, md = _analyze(tmp_path, recs)
    pw = rep["paired"][0]["power"]
    assert pw["method"] == "jeffreys" and pw["power"] is not None and pw["power"] < .99, pw
    assert "不作为样本量决策依据" in md


def test_small_item_count_is_not_estimated(tmp_path):
    recs = [_row(arm, f"T{i:02}", rep, bool(rep)) for arm in ("std", "ptc") for i in range(12) for rep in range(3)]
    pw = _analyze(tmp_path, recs)[0]["paired"][0]["power"]
    assert pw["power"] is None and "12 道" in pw["skipped"], pw


def test_jeffreys_and_gate():
    assert sample_size.jeffreys(0, 1) == .25 and sample_size.jeffreys(1, 1) == .75
    assert sample_size.jeffreys(3, 3) == 3.5 / 4
    assert sample_size.power_skip_reason(24, 1) and sample_size.power_skip_reason(19, 5)
    assert sample_size.power_skip_reason(20, 2) is None


def test_sample_size_cli_refuses_single_pass_pilot(tmp_path):
    f = tmp_path / "results_std_r1.jsonl"
    f.write_text("".join(json.dumps({"task_id": f"T{i}", "pass": i % 2 == 0, "unverified": False, "resampled": 0}) + "\n" for i in range(40)),
                 encoding="utf-8")
    p = subprocess.run([sys.executable, str(BENCH / "sample_size.py"), "--pre", str(f), "--sims", "20"],
                       capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0 and "不估计功效" in p.stdout and "margin" not in p.stdout, p.stdout
