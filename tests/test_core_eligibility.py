"""B01：用发行题库实判标准答案。只在本地复制判分结果构造各臂、遍次和用量。"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
CONFIG = ROOT / "config.example.json"
sys.path.insert(0, str(ROOT / "bench"))
import answers, bench, external_suite, grade, isolation, outcomes, pilot, provenance, run_bench, selftest, suites


def ids(split, tasks=TASKS):
    return {t["task_id"] for t in run_bench.load_tasks(str(tasks), split)}


def test_current_and_historical_suites():
    legacy = suites.load_suite("v1-core")["task_ids"]
    assert provenance.digest(legacy) == "98f63dd7e139864d8fa3ac2f"  # 原 103 题及顺序
    core = suites.load_suite("v2-core")
    assert core["task_ids"] == [t for t in legacy if t not in suites.DIAGNOSTIC_ONLY]
    assert core["task_set"] == ids("main") and len(core["task_ids"]) == 98
    assert len(ids("pool")) == 155 and ids("pool") == ids("main") | ids("reserve")
    assert ids("diagnostic") == suites.DIAGNOSTIC_ONLY
    stress = suites.load_suite("plugin-stress")["task_ids"]
    full = suites.load_suite("full")["task_ids"]
    trusted = suites.load_suite("full-trusted")["task_ids"]
    assert full == legacy + stress and provenance.digest(full) == "fccf8d0358159540d90a5c5a"
    assert trusted == core["task_ids"] + stress and provenance.digest(trusted) == "b8f29fdaf5f7355aad0517f1"
    for path in (ROOT / "suites").glob("*.json"):
        if path.stem not in ("v1-core", "full"):
            assert suites.load_suite(str(path))["task_set"].isdisjoint(suites.DIAGNOSTIC_ONLY)
    for tid in suites.DIAGNOSTIC_ONLY:
        assert not outcomes.usable({"task_id": tid, "pass": True})  # 早期账本缺少信任标记


def test_diagnostic_pilot_never_requests_more_answers_or_projects_cost():
    tasks = {t["task_id"]: t for t in run_bench.load_tasks(str(TASKS), "diagnostic")}
    data = pilot.summarize(run_bench.load_cfg(CONFIG), tasks, [], [])
    assert data["groups"] == {"仅供诊断": 5}
    assert data["formal_cells"] is None and data["projected_cost"] is None
    assert all("无需补跑" in " ".join(item["issues"]) for item in data["items"])


def test_plan_before_dispatch(tmp_path, monkeypatch, capsys):
    # 使用本机 node --version 做预览的版本探测，无需安装 DSH 或配置上游。
    cfg = run_bench.load_cfg(CONFIG)
    cfg.update(dsh_command=["node"], dsh_home=str(tmp_path / "h"), upstream="http://127.0.0.1:1")
    monkeypatch.setattr(bench, "ROOT", str(tmp_path / "pkg"))
    monkeypatch.setattr(bench, "CONFIG", str(CONFIG))
    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench, "health_gate", lambda *_: pytest.fail("预览不能访问上游"))
    args = SimpleNamespace(slots=0, only=None, suite=None, plan=True, unverified=True)
    assert bench.cmd_pre(args) == 0
    assert "待作答 310 份" in capsys.readouterr().out
    for args.suite in (None, "v2-core"):
        assert bench.cmd_stage(args, "stage1") == 0
        assert "待作答 980 份" in capsys.readouterr().out
    args.max_new = 979
    with pytest.raises(SystemExit) as exc:
        bench.cmd_stage(args, "stage1")
    assert exc.value.code == 2 and "超过 --max-new 979" in capsys.readouterr().out
    args.max_new = 10
    args.only = ["know-mmlupro-10359"]
    assert bench.cmd_stage(args, "stage1") == 0
    out = capsys.readouterr().out
    assert "共 98 题" in out and "待作答 10 份" in out
    # --only 选中的是合格题，仍要按原完整计划检查，拒绝先跑一部分再改题单。
    monkeypatch.setattr(bench, "gated", lambda *_: pytest.fail("含诊断题时须在启动前停止"))
    custom = tmp_path / "custom.json"
    custom.write_text(json.dumps({"task_ids": [*args.only, "code-poly-python-grep"]}), encoding="utf8")
    for args.suite in ("v1-core", "full", str(custom)):
        assert bench.cmd_stage(args, "stage1") == 2
        assert bench.cmd_pre(args) == 2
        assert "仅供诊断" in capsys.readouterr().out


@pytest.fixture(scope="module")
def scored():
    # 未预装 Jest 时 grade.js_cache 会尝试联网。与其他 JS 回归一样，在 selftest-js 强制实判。
    kit = Path(os.environ.get("DSHB_NODEKIT") or Path.home() / ".cache" / "nodekit")
    if not shutil.which("node") or not (kit / "node_modules/jest/bin/jest.js").is_file():
        if os.environ.get("DSHB_REQUIRE_JS"):
            pytest.fail("全题单实判需要 Node 和 Jest")
        pytest.skip("未安装 Node 或 Jest，无法实判完整的 160 道标准答案")
    scores = {}
    for task in run_bench.load_tasks(str(TASKS), "all"):
        if task["role"] not in ("main", "reserve", "diagnostic"):
            continue
        tid = task["task_id"]
        with tempfile.TemporaryDirectory() as work:
            answer = Path(work) / "answer"
            shutil.copytree(TASKS / tid / "workspace", answer)
            with answers.view(task["_task_dir"]) as view:
                assert selftest.oracle(task, view, str(answer)), tid
            result = grade.grade(task["_task_dir"], str(answer))
        assert result["pass"] and result["grading_id"], (tid, result)
        # 先核对没有附加题号或角色的原始成绩，避免用名单本身证明名单正确。
        assert outcomes.usable(result) == (task["role"] != "diagnostic"), (tid, result)
        scores[tid] = dict(result, task_id=tid, task_sha=external_suite.task_fingerprint(task),
                           dimension=task["dimension"], cluster=task.get("cluster"))
    assert len(scores) == 160
    assert {t for t, r in scores.items() if r["detail"].get("high_trust") is False} == suites.DIAGNOSTIC_ONLY
    return scores


def ledger(root, scores, tids, *, pre=False):
    cfg = run_bench.load_cfg(CONFIG)
    stage = cfg["stages"]["stage1"]
    arms = [cfg["base_arm"]] if pre else stage["arms"]
    reps = range(cfg["pre_repeats"]) if pre else range(stage["rep_from"], stage["rep_to"])
    plan = None if pre else provenance.plan_stamp(cfg, tids)
    exp = provenance.experiment(cfg, "0.2.2-rc.5", "offline")
    rows = [dict(scores[tid], arm=arm, rep=rep, rid=f"{tid}-{arm}-{rep}", experiment=exp, plan=plan,
                 host=isolation.host_platform(cfg), model=cfg["model"], status="ok", ts=1, wall_s=1,
                 unverified=False, graded=True, resampled=0, max_parallel=cfg["max_parallel"],
                 slots_per_arm=stage["slots_per_arm"], slot_shards=cfg["slot_shards"])
            for tid in tids for arm in arms for rep in reps]
    usage = [dict(tag=r["rid"], status=200, resp_model=cfg["model"], input_tokens=10, output_tokens=1)
             for r in rows]
    for name, records in (("results_std_r0", rows), ("usage_x", usage)):
        (root / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf8")
    return len(rows)


def cli(root, script, *args):
    p = subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "bench" / script), "--runs", str(root),
                        *map(str, args)], cwd=root, capture_output=True, encoding="utf8", timeout=90)
    assert p.returncode == 0, (p.stdout, p.stderr)
    return p.stdout


def test_whole_default_report_and_historical_design(tmp_path, scored):
    def report(*args):
        cli(tmp_path, "analyze.py", "--config", CONFIG, "--out", "report.md", "--json-out", "report.json", *args)
        return json.loads((tmp_path / "report.json").read_bytes())["paired"][0]

    assert ledger(tmp_path, scored, ids("main")) == 980
    pair = report()
    assert pair["n_items"] == pair["cost_n_items"] == 98
    assert pair["non_inferior"] == "是" and not pair["design_issues"]
    assert ledger(tmp_path, scored, suites.load_suite("v1-core")["task_ids"]) == 1030
    assert "不下结论" in report()["non_inferior"]
    for name in ("v1-core", "v2-core"):
        pair = report("--suite", name)
        assert pair["n_items"] == 98 and "不下结论" in pair["non_inferior"]
        assert any(("5 题未能配对" if name == "v1-core" else "原计划") in s for s in pair["design_issues"])


def test_default_calibration_and_old_pilot(tmp_path, scored):
    tasks = tmp_path / "tasks"
    shutil.copytree(TASKS, tasks)
    before = {tid: (tasks / tid / "task.json").read_bytes() for tid in ids("diagnostic")}
    for old in (False, True):
        assert ledger(tmp_path, scored, scored if old else ids("pool"), pre=True) == (320 if old else 310)
        log = cli(tmp_path, "calibrate.py", "--tasks", tasks, "--out", "final.json", "--apply")
        data = json.loads((tmp_path / "final.json").read_bytes())
        assert data["quality"]["complete"] and data["quality"]["unpiloted"] == 0
        assert {t["task_id"] for t in data["final"]} == set(data["pilot_passes"]) == ids("main", tasks) == ids("main")
        assert all((tasks / tid / "task.json").read_bytes() == saved for tid, saved in before.items())
        if old:
            assert "10 条（仅供诊断" in log and "无需补跑" in log
            assert any("仅供诊断" in msg for msg in data["log"])
