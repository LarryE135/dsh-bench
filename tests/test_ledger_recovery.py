"""原始作答、历史评分与人工核查的恢复边界。全部使用临时题和本地账本。"""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import analyze, bench, external_suite, grade_runs, integrity, outcomes, run_bench, snapshot  # noqa: E402


def invoke(monkeypatch, module, runs, *args):
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", [module.__name__, "--runs", str(runs), *map(str, args)])
        m.setattr(grade_runs.socket, "gethostname", lambda: "offline")
        return module.main() or 0


def new_attempt(root, **extra):
    task = root / "tasks" / "T"
    (task / "hidden").mkdir(parents=True)
    spec = dict(task_id="T", role=extra.get("role", "main"), source="test", stratum="unit",
                grader="exact_int", prompt="写下数字 1")
    (task / "task.json").write_text(json.dumps(spec), encoding="utf-8")
    (task / "hidden" / "answer.json").write_text('{"answer":1}', encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(task))
    work = root / "_logs" / "a" / "work"
    work.mkdir(parents=True)
    (work / "ANSWER.txt").write_text("1", encoding="utf-8")
    return dict(arm="std", task_id="T", task_sha=sha, rep=0, rid="a", ts=1, status="ok", graded=True,
                unverified=False, resampled=0, host="linux", model="m", experiment={"id": "test"}, **extra)


def score(monkeypatch, root, *extra):
    return invoke(monkeypatch, grade_runs, root, "--tasks", root / "tasks", "--host", *extra)


@pytest.mark.parametrize("change", [
    dict(unverified=True), dict(unverified=0), dict(resampled=1), dict(status="timeout"),
    dict(task_sha="other"), dict(host="other"), dict(tag="changed"), dict(plan={"id": 1}),
    dict(concurrency={"slot_shards": 2}), dict(graded=False), dict(leak_suspect=True),
])
def test_conflicting_raw_copies_stop_grading_in_both_orders(tmp_path, monkeypatch, change):
    row = new_attempt(tmp_path)
    a, b = tmp_path / "attempts_a.jsonl", tmp_path / "attempts_b.jsonl"
    for first, second in [(row, {**row, **change}), ({**row, **change}, row)]:
        before = [json.dumps(item).encode() for item in (first, second)]
        a.write_bytes(before[0])
        b.write_bytes(before[1])
        assert score(monkeypatch, tmp_path) == 2
        assert [a.read_bytes(), b.read_bytes()] == before
        assert not list(tmp_path.glob("results_*.jsonl"))
        assert not bench.stage_summary({"_experiment": row["experiment"]}, [("std", [0])], str(tmp_path),
                                       tasks_dir=str(tmp_path / "tasks"))
        with pytest.raises(SystemExit, match="原始作答冲突"):
            bench.latest_records(str(tmp_path), prefer_attempt=True, for_resume=True)


def test_identical_copies_then_conflict_after_grade_reaches_report_and_snapshot(tmp_path, monkeypatch):
    row = new_attempt(tmp_path)
    raw = tmp_path / "attempts_x.jsonl"
    integrity.append_jsonl(raw, row)
    integrity.append_jsonl(raw, dict(reversed(list(row.items())), tag="a"))
    assert score(monkeypatch, tmp_path) == 0
    dest = tmp_path / "results_std_r0.jsonl"
    before = dest.read_bytes()
    assert json.loads(before)["pass"] is True
    assert bench.stage_summary({"_experiment": row["experiment"]}, [("std", [0])], str(tmp_path),
                               tasks_dir=str(tmp_path / "tasks"))
    # 旧版已写成绩，之后又合入同一份原始答卷的矛盾副本。
    integrity.append_jsonl(raw, dict(row, unverified=True))
    assert score(monkeypatch, tmp_path, "--regrade") == 2
    assert dest.read_bytes() == before and not list(tmp_path.glob("_regrade_backup_*"))
    result, = outcomes.ledger_rows(tmp_path)
    assert "unverified" in str(outcomes.quality_issues([result]))
    analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    assert "unverified" in analyze.VERSIONED["std"][("T", row["task_sha"], 0)]["design_conflicts"]
    path = tmp_path / "snapshot.json"
    snapshot.export_snapshot(str(tmp_path), "std", path)
    _, frozen = snapshot.load_snapshot(path)
    assert "unverified" in str(outcomes.quality_issues(frozen.values()))


def test_old_conflict_does_not_block_selected_experiment(tmp_path, monkeypatch):
    selected = new_attempt(tmp_path)
    old = dict(selected, rid="old", experiment={"id": "history"})
    for row in [old, dict(old, resampled=1), selected]:
        integrity.append_jsonl(tmp_path / "attempts_x.jsonl", row)
    assert score(monkeypatch, tmp_path, "--experiment", "test") == 0
    assert json.loads((tmp_path / "results_std_r0.jsonl").read_bytes())["rid"] == "a"
    assert score(monkeypatch, tmp_path, "--experiment", "history") == 2


@pytest.mark.parametrize("delayed", [True, False])
@pytest.mark.parametrize("extra", [dict(role="diagnostic"), dict(leak_suspect=True)])
def test_non_scoring_history_is_preserved_and_can_be_regraded(tmp_path, monkeypatch, delayed, extra):
    row = new_attempt(tmp_path, **extra)
    if delayed:
        integrity.append_jsonl(tmp_path / "attempts_x.jsonl", row)
    old = {**row, "pass": True, "frac": 1, "grading_id": "old", "detail": {"message": "original"}}
    assert not outcomes.usable(old)
    dest = tmp_path / "results_std_r0.jsonl"
    before = (json.dumps(old) + "\r\n").encode()
    dest.write_bytes(before)
    work = tmp_path / "_logs" / "a" / "work"
    work.rename(work.with_name("hidden_work"))
    assert score(monkeypatch, tmp_path) == 1
    assert dest.read_bytes() == before == next(tmp_path.glob("_regrade_backup_*/results_*.jsonl")).read_bytes()
    stale, = outcomes.ledger_rows(tmp_path)
    assert stale["grade_status"] == "pending" and stale["pass"] is None
    work.with_name("hidden_work").rename(work)
    (work / "ANSWER.txt").write_text("0", encoding="utf-8")
    assert score(monkeypatch, tmp_path) == 0
    result, = outcomes.ledger_rows(tmp_path)
    assert result["pass"] is False and result["grading_id"] != "old"
    assert not outcomes.usable(result)


@pytest.mark.parametrize("name", [
    "attempts_x.jsonl", "results_x.jsonl", "usage_x.jsonl", "usage_x.jsonl.errors.jsonl",
    "_forgotten.jsonl", "_map.jsonl", "_regrade_failures.jsonl",
])
def test_jsonl_repair_only_restores_format_until_explicit_confirmation(tmp_path, monkeypatch, name):
    bad = b'{"rid":"a",'
    ledger = tmp_path / name
    ledger.write_bytes(b'{"rid":"b"}\n' + bad)
    with pytest.raises(SystemExit, match="损坏"):
        integrity.require_intact(tmp_path)
    assert invoke(monkeypatch, integrity, tmp_path, "--fix") == 0
    assert ledger.read_bytes() == b'{"rid":"b"}\n'
    assert (tmp_path / (name + ".bad")).read_bytes() == bad + b"\n"
    assert not list(integrity.damaged_ledgers(tmp_path))
    assert invoke(monkeypatch, integrity, tmp_path, "--fix") == 0
    assert invoke(monkeypatch, integrity, tmp_path) == 1
    with pytest.raises(SystemExit, match="待核查"):
        integrity.require_intact(tmp_path)
    with pytest.raises(SystemExit, match="待核查"):
        analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    with pytest.raises(SystemExit, match="待核查"):
        snapshot.export_snapshot(str(tmp_path), "std", tmp_path / "snapshot.json")
    assert invoke(monkeypatch, integrity, tmp_path, "--confirm-repair") == 0
    assert not integrity.repair_pending(tmp_path)
    entry, = json.loads(next(tmp_path.glob("_repair_confirmed_*.json")).read_bytes())
    assert entry["backup"] == name + ".bad"
    integrity.require_intact(tmp_path)


def test_confirmation_cannot_ignore_new_damage_or_unresolved_attempts(tmp_path, monkeypatch):
    (tmp_path / "usage_old.jsonl.bad").write_bytes(b"history")
    (tmp_path / "debug.jsonl").write_bytes(b"partial")
    assert invoke(monkeypatch, integrity, tmp_path, "--fix") == 0
    integrity.require_intact(tmp_path)
    for name in ["usage_x.jsonl", "_forgotten.jsonl"]:
        (tmp_path / name).write_bytes(b"partial")
        assert invoke(monkeypatch, integrity, tmp_path, "--confirm-repair") == 1
        assert invoke(monkeypatch, integrity, tmp_path, "--fix") == 0
    assert len(json.loads((tmp_path / "_repair_pending.json").read_bytes())) == 2
    integrity.append_jsonl(tmp_path / "_map.jsonl", {"experiment_id": "test", "rid": "lost"})
    assert invoke(monkeypatch, integrity, tmp_path, "--confirm-repair") == 1
    assert integrity.repair_pending(tmp_path)


def test_restoring_regrade_invalidation_keeps_stale_score_out(tmp_path, monkeypatch):
    row = new_attempt(tmp_path)
    integrity.append_jsonl(tmp_path / "attempts_a.jsonl", row)
    old = {**row, "pass": True, "grading_id": "obsolete"}
    integrity.append_jsonl(tmp_path / "results_std_r0.jsonl", old)
    work = tmp_path / "_logs" / "a" / "work"
    work.rename(work.with_name("held"))
    assert score(monkeypatch, tmp_path) == 1
    failure = tmp_path / "_regrade_failures.jsonl"
    original = failure.read_bytes()
    failure.write_bytes(original[:-4])
    assert invoke(monkeypatch, integrity, tmp_path, "--fix") == 0
    assert not bench.stage_summary({"_experiment": row["experiment"]}, [("std", [0])], str(tmp_path),
                                   tasks_dir=str(tmp_path / "tasks"))
    with pytest.raises(SystemExit, match="待核查"):
        analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    failure.write_bytes(original)
    assert invoke(monkeypatch, integrity, tmp_path, "--confirm-repair") == 0
    assert not analyze.load(tmp_path, analyze.PRICE_DEFAULT)
    assert analyze.EXCLUDED[0]["grade_status"] == "pending"


def test_damaged_pending_list_cannot_be_confirmed(tmp_path, monkeypatch):
    pending = tmp_path / "_repair_pending.json"
    pending.write_bytes(b"[{")
    with pytest.raises(SystemExit, match="清单损坏"):
        invoke(monkeypatch, integrity, tmp_path, "--confirm-repair")
    assert pending.read_bytes() == b"[{"


def test_failed_repair_registration_keeps_source(tmp_path, monkeypatch):
    source = tmp_path / "usage_x.jsonl"
    source.write_bytes(b"partial")
    (tmp_path / "_repair_pending.json.tmp").mkdir()
    with pytest.raises(OSError):
        invoke(monkeypatch, integrity, tmp_path, "--fix")
    assert source.read_bytes() == b"partial"


@pytest.mark.parametrize("flags,expected", [
    ({}, 1), ({"submitted": True}, 1), ({"submitted": 0}, 1), ({"submitted": False}, 0),
])
def test_only_known_pre_dispatch_crash_can_resume(tmp_path, flags, expected):
    row = dict(arm="std", task_id="T", rep=0, rid="a", status="crash", graded=False, **flags)
    if expected:
        with pytest.raises(SystemExit, match="crash"):
            outcomes.resume_record(None, row)
    else:
        assert outcomes.resume_record(None, row) is row
    integrity.append_jsonl(tmp_path / "_forgotten.jsonl", row)
    assert run_bench.forgotten_counts(str(tmp_path), "std", "test", {"T": "sha"}).get(("T", 0), 0) == expected


def test_history_append_separates_valid_last_line_and_propagates_sync_failure(tmp_path, monkeypatch):
    path = tmp_path / "_forgotten.jsonl"
    path.write_bytes(b'{"a":1}')
    integrity.append_raw_jsonl(path, b'{"b":2}\n{"c":3}')
    assert path.read_bytes() == b'{"a":1}\n{"b":2}\n{"c":3}\n'

    def fail(_):
        raise OSError("not synced")

    monkeypatch.setattr(integrity.os, "fsync", fail)
    with pytest.raises(OSError, match="not synced"):
        integrity.append_raw_jsonl(path, b'{"d":4}\n')
