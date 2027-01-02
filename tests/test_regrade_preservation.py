"""用整数题和低信任编程题验证即时成绩、延迟评分、校准和重评的写回边界。"""
import json
import shutil
import sys
from functools import partial
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import analyze, answers, calibrate, external_suite, grade, grade_runs, outcomes, provenance, selftest  # noqa: E402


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


def record_usage(root, *rows):
    usage = [dict(tag=r["rid"], status=200, resp_model=r["model"], input_tokens=10, output_tokens=1) for r in rows]
    (root / "usage_std.jsonl").write_text("".join(json.dumps(u) + "\n" for u in usage), encoding="utf-8")


@pytest.mark.parametrize("delayed", [False, True])
def test_calibration_does_not_regrade_without_archive(tmp_path, monkeypatch, delayed):
    task, dest, result, _ = scored(tmp_path, delayed)
    record_usage(tmp_path, result)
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


def grade_with_legacy_role(monkeypatch, task, answer):
    # 固定判分器实现，只模拟旧加载方式将 calibration_role 带入评分摘要。
    with monkeypatch.context() as m:
        m.setattr(external_suite, "load_task_dir", partial(external_suite.load_task_dir, include_calibration=True))
        result = grade.grade(str(task), str(answer))
    assert result["pass"] and result["grading_id"] and result["grading_id"] != grade_runs._expected_grading_id(task)
    return result


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("role", ["main", "reserve", "dropped"])
def test_same_grader_preserves_score_after_calibration(tmp_path, monkeypatch, delayed, role):
    task, dest, result, work = scored(tmp_path, delayed)
    record_usage(tmp_path, result)
    args = ("--tasks", task.parent, "--runs", tmp_path)
    assert command(monkeypatch, calibrate, *args, "--apply", "--repeats", 1, "--out", tmp_path / "ids.json") == 0
    meta = task / "task.json"
    data = json.loads(meta.read_bytes())
    assert data["calibration_role"] == "main"
    meta.write_text(json.dumps(dict(data, calibration_role=role)), encoding="utf-8")
    current_id = result["grading_id"]
    result.update(grade_with_legacy_role(monkeypatch, task, tmp_path / "answer"))
    dest.write_bytes((json.dumps(result) + "\r\n").encode())
    before = dest.read_bytes()
    # 原地升级和重新安装题库（不再有校准字段）均可核对旧摘要。
    assert command(monkeypatch, grade_runs, *args, "--host") == 0
    data.pop("calibration_role")
    meta.write_text(json.dumps(data), encoding="utf-8")
    assert command(monkeypatch, grade_runs, *args, "--host") == 0
    assert not list(tmp_path.glob("_regrade*")) and not list(tmp_path.glob("attempts_legacy_*"))
    assert command(monkeypatch, grade_runs, *args, "--host", "--regrade") == 1
    assert not outcomes.stale_scores(tmp_path) and dest.read_bytes() == before
    assert analyze.pre_pass_rates(dest)["T"][1] == [True]
    work.mkdir(parents=True)
    (work / "ANSWER.txt").write_text("0", encoding="utf-8")
    assert command(monkeypatch, grade_runs, *args, "--host", "--regrade") == 0
    new = json.loads(dest.read_bytes())
    assert not new["pass"] and new["grading_id"] == current_id
    assert next(tmp_path.glob("_regrade_backup_*/results_*.jsonl")).read_bytes() == before


@pytest.mark.parametrize("change", ["hidden", "version", "grader", "implementation", "unknown_role"])
def test_calibration_is_not_a_general_grading_id_exemption(tmp_path, monkeypatch, change):
    task, dest, old, _ = scored(tmp_path, False)
    previous = dict(external_suite.load_task_dir(task), calibration_role="main")
    hidden = grade._snapshot_hidden(task)
    # 固定账本的题目指纹，单独检验 grading_id 这道防线。
    if change == "hidden":
        hidden["answer.json"] = b'{"answer":2}'
    elif change == "version":
        previous["version"] = "previous"
    elif change == "grader":
        previous["grader"] = "mcq"
    elif change == "unknown_role":
        previous["calibration_role"] = "unknown"
    with monkeypatch.context() as m:
        if change == "implementation":
            file_digest = provenance.file_digest
            m.setattr(provenance, "file_digest", lambda path: "0" * 64 if path == grade.__file__ else file_digest(path))
        old["grading_id"] = grade._grading_id(previous, hidden)
    dest.write_bytes((json.dumps(old) + "\n").encode())
    before = dest.read_bytes()
    assert command(monkeypatch, grade_runs, "--tasks", task.parent, "--runs", tmp_path, "--host") == 1
    assert dest.read_bytes() == before and outcomes.stale_scores(tmp_path)
    assert not analyze.pre_pass_rates(dest)


@pytest.mark.parametrize("delayed", [False, True])
def test_same_grader_preserves_calibrated_grep_diagnostic_score(tmp_path, monkeypatch, delayed):
    tid = "code-poly-python-grep"
    task = tmp_path / "tasks" / tid
    with answers.view(Path(grade_runs.TASKS) / tid) as view:
        shutil.copytree(view, task)
    meta = task / "task.json"
    data = json.loads(meta.read_bytes())
    meta.write_text(json.dumps(dict(data, role="main", calibration_role="main")), encoding="utf-8")
    loaded = external_suite.load_task_dir(task)
    answer = tmp_path / "answer"
    shutil.copytree(task / "workspace", answer)
    assert selftest.oracle(loaded, str(task), str(answer))
    att = dict(arm="std", task_id=tid, task_sha=external_suite.task_fingerprint(loaded), rep=0,
               rid="grep", ts=1, status="ok", graded=True, unverified=False, resampled=0)
    if delayed:
        (tmp_path / "attempts_std_r0.jsonl").write_text(json.dumps(att) + "\n", encoding="utf-8")
    old = {**att, **grade_with_legacy_role(monkeypatch, task, answer)}
    assert old["detail"]["high_trust"] is False and not outcomes.usable(old)
    dest = tmp_path / "results_std_r0.jsonl"
    dest.write_bytes((json.dumps(old) + "\r\n").encode())
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    assert command(monkeypatch, grade_runs, *args) == 0
    assert not list(tmp_path.glob("_regrade*"))
    assert command(monkeypatch, grade_runs, *args, "--regrade") == 1
    assert not outcomes.stale_scores(tmp_path) and dest.read_bytes() == before
    assert list(outcomes.ledger_rows(tmp_path)) == [old] and not analyze.pre_pass_rates(dest)
    shutil.copytree(answer, tmp_path / "_logs" / "grep" / "work")
    assert command(monkeypatch, grade_runs, *args, "--regrade") == 0
    new = json.loads(dest.read_bytes())
    assert new["pass"] and new["detail"]["high_trust"] is False and not outcomes.usable(new)
    assert new["grading_id"] == grade_runs._expected_grading_id(task)


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("fault", ["missing", "grader_error", "exception", "structural", "missing_id", "wrong_id"])
@pytest.mark.parametrize("low_trust", [False, True])
def test_stale_grade_kept_but_not_counted_until_success(tmp_path, monkeypatch, delayed, forced, fault, low_trust):
    task, dest, old, work = scored(tmp_path, delayed)
    if low_trust:
        old["detail"]["high_trust"] = False
    old["grading_id"] = "previous"
    dest.write_bytes((json.dumps(old) + "\r\n").encode())
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    with monkeypatch.context() as m:
        if fault != "missing":
            work.mkdir(parents=True)
        if fault == "grader_error":
            m.setattr(grade, "grade", lambda *a, **kw: grade.result(False, grader_error="failed"))
        if fault in ("structural", "missing_id", "wrong_id"):
            score = grade.result(False)
            if fault == "structural":
                score.update(detail={"mode": "structural_only"}, grading_id=grade_runs._expected_grading_id(task))
            elif fault == "wrong_id":
                score["grading_id"] = "wrong"
            m.setattr(grade, "grade", lambda *a, **kw: score)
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


@pytest.mark.parametrize("field,first,second", [
    ("unverified", True, False), ("max_parallel", 6, 2),
    ("plan", {"base": "A"}, {"base": "B"}), ("cluster", "X", "Y"),
])
@pytest.mark.parametrize("forced", [False, True])
def test_conflicting_attempts_refuse_before_writing(tmp_path, monkeypatch, capsys, field, first, second, forced):
    task, dest, _, work = scored(tmp_path, True)
    work.mkdir(parents=True)
    (work / "ANSWER.txt").write_text("0", encoding="utf-8")
    if not forced:
        dest.unlink()
    src = tmp_path / "attempts_std_r0.jsonl"
    copy = tmp_path / "attempts_copy.jsonl"
    att = json.loads(src.read_bytes())
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    for left, right in ((first, second), (second, first)):
        src.write_text(json.dumps({**att, field: left}) + "\n", encoding="utf-8")
        copy.write_text(json.dumps({**att, field: right}) + "\n", encoding="utf-8")
        before = {p: p.read_bytes() for p in tmp_path.glob("*.jsonl")}
        assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 2
        out = capsys.readouterr().out
        assert "rid=a" in out and field in out
        assert {p: p.read_bytes() for p in tmp_path.glob("*.jsonl")} == before
        assert not list(tmp_path.glob("_regrade*"))


@pytest.mark.parametrize("case", ["unhashed", "different", "different_copies"])
@pytest.mark.parametrize("forced", [False, True])
def test_grade_checks_all_originals_for_a_selected_rid(tmp_path, monkeypatch, case, forced):
    task, dest, score, work = scored(tmp_path, True)
    monkeypatch.setattr(grade_runs, "TASKS", str(task.parent))
    work.mkdir(parents=True)
    (work / "ANSWER.txt").write_text("0", encoding="utf-8")
    src = tmp_path / "attempts_std_r0.jsonl"
    att = json.loads(src.read_bytes())
    other = dict(att, task_sha="old", max_parallel=2)
    originals = [other]
    if case == "unhashed":
        # 本题库默认接收无指纹原件，另一原件的旧指纹不能改变它的入选条件。
        originals.append(dict(att, task_sha=None, unverified=True))
        originals.append(dict(att, rid="b"))
        score["rid"] = "b"
        shutil.copytree(work, work.parents[1] / "b" / "work")
    elif case == "different_copies":
        originals.append(dict(att, task_sha="old"))
    score["grading_id"] = "obsolete"
    dest.write_text(json.dumps(score) + "\n", encoding="utf-8")
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    for order in (originals, originals[::-1]):
        src.write_text("".join(json.dumps(r) + "\n" for r in order), encoding="utf-8")
        before = {p: p.read_bytes() for p in tmp_path.glob("*.jsonl")}
        assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 2
        assert {p: p.read_bytes() for p in tmp_path.glob("*.jsonl")} == before
        assert not list(tmp_path.glob("_regrade*"))


@pytest.mark.parametrize("obsolete", [False, True])
@pytest.mark.parametrize("options", [(), ("--legacy-unhashed", "include"), ("--regrade",),
                                     ("--legacy-unhashed", "include", "--regrade")])
def test_verified_original_can_restore_missing_result_fingerprint(tmp_path, monkeypatch, obsolete, options):
    task, dest, score, work = scored(tmp_path, True)
    shutil.copytree(tmp_path / "answer", work)
    raw = tmp_path / "attempts_std_r0.jsonl"
    original = raw.read_bytes()
    sha = score.pop("task_sha")
    if obsolete:
        score["grading_id"] = "obsolete"
    dest.write_text(json.dumps(score) + "\n", encoding="utf-8")
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    assert command(monkeypatch, grade_runs, *args, *options) == 0
    result = json.loads(dest.read_bytes())
    assert result["task_sha"] == sha and result["pass"]
    assert raw.read_bytes() == original
    assert next(tmp_path.glob("_regrade_backup_*/results_*.jsonl")).read_bytes() == before
    assert analyze.pre_pass_rates(tmp_path) == {"T": (sha, [True])}
    assert not outcomes.stale_scores(tmp_path)
    restored = dest.read_bytes()
    assert command(monkeypatch, grade_runs, *args) == 0
    assert dest.read_bytes() == restored
    assert len(list(tmp_path.glob("_regrade_backup_*"))) == 1


def test_missing_score_fingerprint_waits_for_archive(tmp_path, monkeypatch):
    task, dest, score, work = scored(tmp_path, True)
    sha = score.pop("task_sha")
    before = (json.dumps(score) + "\r\n").encode()
    dest.write_bytes(before)
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    assert command(monkeypatch, grade_runs, *args) == 1
    assert dest.read_bytes() == before
    assert provenance.digest(score) in outcomes.stale_scores(tmp_path)
    shutil.copytree(tmp_path / "answer", work)
    assert command(monkeypatch, grade_runs, *args) == 0
    assert analyze.pre_pass_rates(tmp_path) == {"T": (sha, [True])}


def test_identical_attempts_grade_once(tmp_path, monkeypatch):
    task, dest, _, work = scored(tmp_path, True)
    dest.unlink()
    shutil.copytree(tmp_path / "answer", work)
    shutil.copyfile(tmp_path / "attempts_std_r0.jsonl", tmp_path / "attempts_copy.jsonl")
    assert command(monkeypatch, grade_runs, "--tasks", task.parent, "--runs", tmp_path, "--host") == 0
    assert json.loads(dest.read_bytes())["pass"]


@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("sha", ["other-version", None])
def test_regrade_reports_filtered_legacy_scores_once(tmp_path, monkeypatch, capsys, delayed, sha):
    task, dest, old, _ = scored(tmp_path, delayed)
    old["task_sha"] = sha
    for path in tmp_path.glob("*.jsonl"):
        path.write_text((json.dumps(old) + "\n") * 2, encoding="utf-8")
    before = dest.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host", "--regrade")
    assert command(monkeypatch, grade_runs, *args) == 0
    out = capsys.readouterr().out
    assert "跳过 1 条" in out and ("无指纹" if sha is None else "指纹与当前题库不同") in out
    assert dest.read_bytes() == before and not list(tmp_path.glob("_regrade*"))


def test_calibration_checks_old_and_new_ids_against_the_selected_task(tmp_path, monkeypatch):
    task, dest, current, _ = scored(tmp_path, False)
    old = dict(current, rep=1, rid="old", grading_id=grade_runs._expected_grading_id(task, calibration_role="main"))
    record_usage(tmp_path, current, old)
    dest.write_text("".join(json.dumps(r) + "\n" for r in [current, old]), encoding="utf-8")
    out = tmp_path / "calibration.json"
    args = ("--tasks", task.parent, "--runs", tmp_path, "--repeats", 2, "--out", out)
    assert command(monkeypatch, calibrate, *args) == 0
    assert json.loads(out.read_bytes())["pilot_passes"] == {"T": [True, True]}
    original = out.read_bytes()
    (task / "hidden" / "answer.json").write_text('{"answer":2}', encoding="utf-8")
    assert command(monkeypatch, calibrate, *args) == 2
    assert out.read_bytes() == original


@pytest.mark.parametrize("extra", [{"experiment": {"id": "other"}}, {"task_id": "other"}])
@pytest.mark.parametrize("source", ["results", "attempts"])
@pytest.mark.parametrize("forced", [False, True])
def test_filtered_grade_ignores_conflicts_outside_selected_answers(tmp_path, monkeypatch, extra, source, forced):
    task, dest, _, work = scored(tmp_path, True)
    dest.unlink()
    shutil.copytree(tmp_path / "answer", work)
    original = json.loads((tmp_path / "attempts_std_r0.jsonl").read_bytes())
    other = dict(original, rid="other", **extra)
    path = tmp_path / f"{source}_other.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in (other, dict(other, unverified=True),
                                                            dict(other, rep=1))), encoding="utf-8")
    before = path.read_bytes()
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host", "--experiment", "test", "--prefix", "T")
    assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 0
    assert json.loads(dest.read_bytes())["pass"]
    assert path.read_bytes() == before
    # 与目标共用归档时必须仍能发现另一实验或题号的冲突。
    path.write_text(json.dumps(dict(other, rid="a")) + "\n", encoding="utf-8")
    old = dest.read_bytes()
    assert command(monkeypatch, grade_runs, *args, "--regrade") == 2
    assert dest.read_bytes() == old


@pytest.mark.parametrize("source", ["attempts", "results", "both"])
@pytest.mark.parametrize("container", [None, "experiment", "run_conditions", "concurrency"])
@pytest.mark.parametrize("forced", [False, True])
def test_regrading_distinguishes_raw_conflicts_from_partial_scores(tmp_path, monkeypatch, source, container, forced):
    task, dest, old, work = scored(tmp_path, source != "results")
    shutil.copytree(tmp_path / "answer", work)
    if not forced:
        old["grading_id"] = "obsolete"
    conditions = dict(max_parallel=2, slots_per_arm=3, slot_shards=4)
    known = dict(old)
    if container:
        known[container] = {**old.get(container, {}), **conditions}
    else:
        known.update(conditions)
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    for order in ([old, known], [known, old]):
        if source == "attempts":
            dest.unlink(missing_ok=True)
            rows = [grade_runs._as_attempt(r) for r in order]
            original = tmp_path / "attempts_std_r0.jsonl"
            original.write_text("".join(json.dumps(r) + "\n" for r in rows))
            # 两份原件不一致须先核查。只有原件与历史成绩间或多份成绩间才可以补齐缺项。
            before = original.read_bytes()
            assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 2
            assert not dest.exists() and original.read_bytes() == before
            assert all(r.get("attempt_conflicts") for r in outcomes.ledger_rows(str(tmp_path)))
            continue
        else:
            for path in tmp_path.glob("attempts_legacy_*.jsonl"):
                path.unlink()
            dest.write_text("".join(json.dumps(r) + "\n" for r in (order if source == "results" else [known])))
        assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 0
        for r in [json.loads(dest.read_bytes()), *outcomes.ledger_rows(str(tmp_path), prefer_attempt=True)]:
            for key, v in conditions.items():
                assert set(outcomes.condition_values(r, key)) == {v}


@pytest.mark.parametrize("reverse", [False, True])
def test_legacy_experiment_with_only_concurrency_is_partial_evidence(tmp_path, monkeypatch, reverse):
    task, dest, old, work = scored(tmp_path, False)
    shutil.copytree(tmp_path / "answer", work)
    old.pop("experiment")
    rows = [old, dict(old, experiment={"max_parallel": 2})]
    dest.write_text("".join(json.dumps(r) + "\n" for r in (rows[::-1] if reverse else rows)), encoding="utf-8")
    assert analyze.pre_pass_rates(tmp_path)["T"][1] == [True]
    assert command(monkeypatch, grade_runs, "--tasks", task.parent, "--runs", tmp_path, "--host", "--regrade") == 0
    assert json.loads(dest.read_bytes())["max_parallel"] == 2
    assert outcomes.linked_conflicts([old, dict(old, experiment={"model": "other"})]) == ["experiment"]
    assert outcomes.attempt_conflicts(rows)


@pytest.mark.parametrize("forced", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
def test_tied_wall_time_survives_multiple_regrades(tmp_path, monkeypatch, forced, reverse):
    task, dest, old, work = scored(tmp_path, False)
    shutil.copytree(tmp_path / "answer", work)
    if not forced:
        old["grading_id"] = "obsolete"
    times = [222, 2] if reverse else [2, 222]
    dest.write_text("".join(json.dumps(dict(old, wall_s=t)) + "\n" for t in times))
    args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
    for regrade in (forced, True):
        assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if regrade else [])) == 0
        row = json.loads(dest.read_bytes())
        assert row["pass"] and row["timing_conflict"] and row["wall_s"] == 2
        assert {json.loads(s)[0] for s in row["evidence_conflict"]["timing_evidence"]} == {2, 222}
        assert analyze.summarize({"T": row})[2]["wall_ok"] == 0


def test_regrade_cannot_overwrite_different_validation_evidence(tmp_path, monkeypatch):
    task, dest, _, work = scored(tmp_path, True)
    shutil.copytree(tmp_path / "answer", work)
    src = tmp_path / "attempts_std_r0.jsonl"
    src.write_text(json.dumps(dict(json.loads(src.read_bytes()), unverified=True)) + "\n", encoding="utf-8")
    old = dest.read_bytes()
    assert command(monkeypatch, grade_runs, "--tasks", task.parent, "--runs", tmp_path, "--host", "--regrade") == 2
    assert dest.read_bytes() == old and not list(tmp_path.glob("_regrade*"))


@pytest.mark.parametrize("forced", [False, True])
def test_results_only_grade_cannot_resolve_a_tie_by_file_order(tmp_path, monkeypatch, forced):
    task, dest, old, work = scored(tmp_path, False)
    shutil.copytree(tmp_path / "answer", work)
    if not forced:
        old["grading_id"] = "obsolete"
    copies = [dict(old, unverified=True), old]
    for order in (copies, copies[::-1]):
        dest.write_text("".join(json.dumps(r) + "\n" for r in order), encoding="utf-8")
        before = dest.read_bytes()
        args = ("--tasks", task.parent, "--runs", tmp_path, "--host")
        assert command(monkeypatch, grade_runs, *args, *(["--regrade"] if forced else [])) == 2
        assert dest.read_bytes() == before and not list(tmp_path.glob("attempts_*.jsonl"))
        with pytest.raises(SystemExit):
            analyze.pre_pass_rates(tmp_path)
