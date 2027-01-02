"""离线核对预跑诊断、实际选题与失败回滚。"""
import json
import os
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import calibrate, external_suite, grade, pilot, run_bench  # noqa: E402


def _dump(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False) + "\n", encoding="utf-8")


@pytest.fixture
def pre(tmp_path, monkeypatch):
    tasks = tmp_path / "tasks"
    runs = tmp_path / "runs_pre"
    runs.mkdir()
    config = tmp_path / "config.json"
    suite = tmp_path / "suite.json"
    out = tmp_path / "final.json"
    _dump(suite, {"task_ids": ["A", "B", "R"]})
    _dump(out, {"previous": True})
    cfg = dict(arms={"std": {}}, stages={"stage1": {"rep_from": 0, "rep_to": 2}}, final_stage="stage1",
               model="alias", model_version_expected="m", pre_repeats=2, reasoning_effort="high")
    scores, usage = [], []
    for tid in ("A", "B", "R"):
        folder = tasks / tid
        (folder / "hidden").mkdir(parents=True)
        _dump(folder / "task.json", dict(task_id=tid, role="reserve" if tid == "R" else "main", grader="exact_int",
                                         source="test", stratum="one", dimension="unit", prompt="1+1"))
        _dump(folder / "hidden" / "answer.json", {"answer": 2})
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(folder))
        for rep in range(2):
            rid = tid + str(rep)
            work = runs / "_logs" / rid / "work"
            work.mkdir(parents=True)
            (work / "ANSWER.txt").write_text("3" if tid == "A" else "2", encoding="utf-8")
            scores.append(dict(grade.grade(str(folder), str(work)), arm="std", task_id=tid, task_sha=sha,
                               rid=rid, rep=rep, status="ok", ts=1, graded=True, resampled=0, unverified=False,
                               host="windows", model="alias", experiment=dict(id="pre", model="alias",
                               model_version_expected="m", reasoning_effort="high")))
            usage.append(dict(tag=rid, status=200, resp_model="m", input_tokens=10, output_tokens=2))

    def save():
        _dump(config, cfg)
        for name, rows in (("results_std_r0", scores), ("usage_x", usage)):
            (runs / (name + ".jsonl")).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def report():
        save()
        return pilot.report(cfg, str(config), str(runs), str(tasks), str(suite), None)

    def apply(*args, configured=True, target=out):
        save()
        argv = ["calibrate", "--tasks", str(tasks), "--runs", str(runs), "--out", str(target), *args]
        if configured:
            argv += ["--config", str(config)]
        monkeypatch.setattr(sys, "argv", argv)
        try:
            return calibrate.main() or 0
        except SystemExit as ex:
            return ex.code

    def state():
        return {p: p.read_bytes() for p in [out, *tasks.glob("*/task.json")] if p.exists()}

    return SimpleNamespace(tasks=tasks, runs=runs, out=out, cfg=cfg, scores=scores, usage=usage,
                           apply=apply, report=report, state=state, pending=tasks / run_bench.CALIBRATION_PENDING)


@pytest.mark.parametrize("fault", [
    "mixed_model", "no_usage", "unknown_model", "stale", "missing_gid", "mixed_host", "missing_host",
    "extra", "extra_resampled", "missing", "unverified", "resampled", "grader_error", "pending", "missing_rid",
    "different_model", "different_effort", "missing_experiment", "missing_archive", "stale_task",
])
def test_bn07_rejected_evidence_cannot_replace_a_task(pre, fault):
    first = pre.scores[0]
    if fault == "mixed_model":
        pre.usage[0]["resp_model"] = "different"
    elif fault == "no_usage":
        pre.usage.clear()
    elif fault == "unknown_model":
        pre.usage.append(dict(tag=first["rid"], status=200, input_tokens=10, output_tokens=2))
    elif fault in ("stale", "missing_gid"):
        for r in pre.scores[:2]:
            if fault == "stale":
                r["grading_id"] = "old"
            else:
                del r["grading_id"]
    elif fault in ("mixed_host", "missing_host"):
        first["host"] = "linux" if fault == "mixed_host" else None
    elif fault.startswith("extra"):
        pre.scores.append(dict(first, rid="A2", rep=2, resampled=int(fault == "extra_resampled")))
        pre.usage.append(dict(pre.usage[0], tag="A2"))
    elif fault == "missing":
        pre.scores.pop(0)
    elif fault == "unverified":
        first["unverified"] = True
    elif fault == "resampled":
        first["resampled"] = 1
    elif fault == "grader_error":
        first["detail"] = {"grader_error": "failed"}
    elif fault == "pending":
        first["graded"] = False
    elif fault == "missing_archive":
        first.update(status="work_missing", graded=False, detail={"grader_error": "work_missing"})
    elif fault == "stale_task":
        for r in pre.scores[:2]:
            r["task_sha"] = "previous"
    elif fault == "missing_rid":
        first["tag"] = first.pop("rid")
    elif fault == "different_model":
        first["model"] = "other"
    elif fault == "different_effort":
        first["experiment"]["reasoning_effort"] = "low"
    elif fault == "missing_experiment":
        for r in pre.scores:
            r["experiment"].pop("id")
    before = pre.state()
    report = pre.report()
    assert report["warnings"] and report["pass_rate"] is None
    for configured in (False, True):
        assert pre.apply("--apply", configured=configured) == 2
        assert pre.state() == before and not pre.pending.exists()


@pytest.mark.parametrize("key,value", [("model", "other"), ("model_version_expected", "other"),
                                       ("reasoning_effort", "low"), ("pre_repeats", 1)])
def test_bn07_current_config_applies_to_all_records(pre, key, value):
    before = pre.state()
    pre.cfg[key] = value
    assert pre.report()["pass_rate"] is None
    for mode in ("--dry", "--apply"):
        assert pre.apply(mode) == 2 and pre.state() == before


@pytest.mark.parametrize("configured", [True, False])
def test_bn07_missing_cost_alone_allows_verified_selection(pre, configured):
    pre.usage[0].pop("output_tokens")
    report = pre.report()
    assert report["projected_cost"] is None and report["pass_rate"] == pytest.approx(2 / 3)
    assert pre.apply("--apply", configured=configured) == 0
    doc = json.loads(pre.out.read_bytes())
    assert doc["quality"]["verified"] and doc["quality"]["complete"]
    assert set(doc["pilot_passes"]) == {"B", "R"}
    assert {t["task_id"] for t in run_bench.load_tasks(pre.tasks, "main")} == {"B", "R"}
    assert not pre.pending.exists()


def test_d06_read_only_reserve_never_publishes_partial_state(pre):
    pre.out.unlink()
    reserve = pre.tasks / "R" / "task.json"
    mode = reserve.stat().st_mode
    before = pre.state()
    reserve.chmod(stat.S_IREAD)
    try:
        assert pre.apply("--apply") == 2
    finally:
        reserve.chmod(mode)
    assert not pre.pending.exists() and pre.state() == before
    assert {t["task_id"] for t in run_bench.load_tasks(pre.tasks, "main")} == {"A", "B"}


def test_d06_manifest_cannot_replace_a_task_after_verification(pre):
    before = pre.state()
    assert pre.apply("--apply", target=pre.tasks / "R" / "task.json") == 2
    assert pre.state() == before and not pre.pending.exists()


@pytest.mark.parametrize("fault", ["role", "list", "mismatch"])
def test_d06_late_failure_restores_exact_bytes(pre, monkeypatch, fault):
    before = pre.state()
    replace = os.replace
    load = external_suite.load_tasks_from_dir
    attempted = []

    def fail(src, dst):
        attempted.append(Path(dst))
        if ((fault == "role" and Path(dst) == pre.tasks / "R" / "task.json")
                or (fault == "list" and Path(dst) == pre.out)):
            raise PermissionError("cannot replace")
        return replace(src, dst)

    def reload(*args, **kwargs):
        actual = load(*args, **kwargs)
        return actual[:-1] if fault == "mismatch" and pre.pending.exists() else actual

    monkeypatch.setattr(os, "replace", fail)
    monkeypatch.setattr(external_suite, "load_tasks_from_dir", reload)
    assert pre.apply("--apply") == 2
    assert pre.tasks / "A" / "task.json" in attempted
    assert not pre.pending.exists() and pre.state() == before
    assert {t["task_id"] for t in run_bench.load_tasks(pre.tasks, "main")} == {"A", "B"}


def test_d06_failed_rollback_retains_backup_and_stops_launch(pre, monkeypatch):
    before = pre.state()
    replace = os.replace

    def fail(src, dst):
        if Path(dst) == pre.tasks / "R" / "task.json" or Path(src).name == "A.before":
            raise PermissionError("simulated lock")
        return replace(src, dst)

    monkeypatch.setattr(os, "replace", fail)
    assert pre.apply("--apply") == 2
    assert pre.out.read_bytes() == before[pre.out]
    assert (pre.pending / "A.before").read_bytes() == before[pre.tasks / "A" / "task.json"]
    assert (pre.tasks / "B" / "task.json").read_bytes() == before[pre.tasks / "B" / "task.json"]
    with pytest.raises(SystemExit, match="校准尚未完成"):
        run_bench.load_tasks(pre.tasks, "main")
    assert "校准尚未完成" in pre.apply("--apply")
