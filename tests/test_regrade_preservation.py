"""用真实整数判分验证即时成绩、延迟评分、校准和重评的写回边界。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import analyze, calibrate, external_suite, grade, grade_runs, outcomes  # noqa: E402


def command(monkeypatch, module, *args):
    monkeypatch.setattr(sys, "argv", [module.__name__, *map(str, args)])
    monkeypatch.setattr(grade_runs.socket, "gethostname", lambda: "offline")
    return module.main() or 0


def scored(tmp_path, delayed):
    task = tmp_path / "tasks" / "T"
    (task / "hidden").mkdir(parents=True)
    (task / "task.json").write_text(json.dumps(dict(task_id="T", source="test", role="main", stratum="test",
                                                     grader="exact_int", prompt="one")), encoding="utf-8")
    (task / "hidden" / "answer.json").write_text('{"answer":1}', encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(task))
    att = dict(arm="std", task_id="T", task_sha=sha, rep=0, rid="a", ts=1, status="ok", graded=True,
               unverified=False, resampled=0, host="linux", model="m", experiment={"id": "test", "model": "m"})
    if delayed:
        (tmp_path / "attempts_std_r0.jsonl").write_text(json.dumps(att) + "\n", encoding="utf-8")
    answer = tmp_path / "answer"
    answer.mkdir()
    (answer / "ANSWER.txt").write_text("1", encoding="utf-8")
    result = {**att, **grade.grade(str(task), str(answer))}
    assert result["pass"] and result["grading_id"] == grade_runs._expected_grading_id(task)
    dest = tmp_path / "results_std_r0.jsonl"
    dest.write_text(json.dumps(result) + "\n", encoding="utf-8")
    return task, dest, result, tmp_path / "_logs" / "a" / "work"


@pytest.mark.parametrize("delayed", [False, True])
def test_calibration_does_not_regrade_without_archive(tmp_path, monkeypatch, delayed):
    task, dest, result, _ = scored(tmp_path, delayed)
    (tmp_path / "usage_std.jsonl").write_text(json.dumps(dict(tag="a", status=200, resp_model="m",
                                                           input_tokens=10, output_tokens=1)) + "\n", encoding="utf-8")
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path)
    for _ in range(2):
        assert command(monkeypatch, calibrate, *args, "--apply", "--repeats", 1, "--out", tmp_path / "ids.json") == 0
        meta = json.loads((task / "task.json").read_bytes())
        assert meta["calibration_role"] == "main" and meta["layer"] == "easy"
        assert grade_runs._expected_grading_id(task) == result["grading_id"]
        assert command(monkeypatch, grade_runs, *args, "--host") == 0
    assert dest.read_bytes() == before
    assert not list(tmp_path.glob("_regrade*")) and not list(tmp_path.glob("attempts_legacy_*"))


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("fault", ["missing", "grader_error", "exception"])
def test_stale_grade_kept_but_not_counted_until_success(tmp_path, monkeypatch, delayed, forced, fault):
    task, dest, old, work = scored(tmp_path, delayed)
    old["grading_id"] = "previous"
    dest.write_bytes((json.dumps(old) + "\r\n").encode())
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    with monkeypatch.context() as m:
        if fault != "missing":
            work.mkdir(parents=True)
        if fault == "grader_error":
            m.setattr(grade, "grade", lambda *a, **kw: grade.result(False, grader_error="failed"))
        if fault == "exception":
            def unavailable(*args, **kwargs):
                raise RuntimeError("offline")
            m.setattr(grade_runs, "grade_one", unavailable)
        assert command(m, grade_runs, *args, *(["--regrade"] if forced else [])) == 1
    assert dest.read_bytes() == before == next(tmp_path.glob("_regrade_backup_*/results_*.jsonl")).read_bytes()
    failure = json.loads((tmp_path / "_regrade_failures.jsonl").read_bytes())
    assert failure["rid"] == "a" and failure["stale_score"]
    assert not analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    assert analyze.EXCLUDED[0]["grade_status"] == "pending"
    assert not analyze.pre_pass_rates(dest)
    work.mkdir(parents=True, exist_ok=True)
    (work / "ANSWER.txt").write_text("0", encoding="utf-8")
    assert command(monkeypatch, grade_runs, *args) == 0
    new = json.loads(dest.read_bytes())
    assert not new["pass"] and new["grading_id"] == grade_runs._expected_grading_id(task)
    assert list(outcomes.ledger_rows(tmp_path)) == [new]
    assert analyze.pre_pass_rates(dest)["T"][1] == [False]
    assert command(monkeypatch, grade_runs, *args) == 0
    assert json.loads(dest.read_bytes()) == new
