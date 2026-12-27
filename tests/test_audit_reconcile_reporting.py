"""Regression checks for the 2026-12-22 reporting, ledger and snapshot findings."""
import copy
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import analyze  # noqa: E402
import external_suite  # noqa: E402
import grade_runs  # noqa: E402
import provenance  # noqa: E402
import outcomes  # noqa: E402
import scorecard  # noqa: E402
import snapshot  # noqa: E402


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _rows(path, rs):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rs), encoding="utf-8")


def _cli(script, *args, expected=0, timeout=60):
    p = subprocess.run([sys.executable, "-X", "utf8", str(BENCH / script), *map(str, args)],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=timeout)
    assert p.returncode == expected, (p.stdout[-1200:], p.stderr[-1200:])
    return p


# ------------------------------------------------- DS-01 snapshots

def _alias_fixture(tmp_path):
    tid = "know-synth-alias"
    t = tmp_path / "tasks" / tid
    (t / "inputs").mkdir(parents=True)
    _write(t / "task_manifest.json", {"task_id": tid, "dimension": "知识", "outputs": {"answer.txt": {"type": "text"}}})
    (t / "prompt.md").write_text("A synthetic external task.", encoding="utf-8")
    task = external_suite.load_task_dir(str(t))
    canonical = external_suite.task_fingerprint(task, str(t))
    legacy = external_suite.task_fingerprint(task, str(t), legacy_grader="office_structural")
    assert canonical != legacy
    cfg = tmp_path / "cfg.json"
    _write(cfg, {"currency": "USD", "pricing_usd_per_mtok": {"cache_hit": 1, "cache_miss": 1, "output": 1}})
    return t.parent, cfg, tid, canonical, legacy


def _snap_row(tid, sha, passed, graded_at, rid):
    return {"arm": "std", "task_id": tid, "task_sha": sha, "rep": 0, "rid": rid, "tag": rid,
            "ts": 200, "graded_at": graded_at, "status": "ok", "graded": True, "frac": int(passed),
            "pass": passed, "host": "linux", "model": "fake", "wall_s": 8}


def _load_ids(tmp_path, rows, canonical, scope):
    snap = tmp_path / "baseline.json"
    _write(snap, {"schema_version": 1, "arm": "std", "currency": "$", "model": "fake", "records": rows, "excluded": []})
    _, recs = snapshot.load_snapshot_versioned(str(snap), expected_arm="std")
    return analyze.scope_records(recs, scope), snap


def test_ds01_normalized_alias_conflict_rejected_in_both_orders(tmp_path):
    tasks, cfg, tid, canonical, legacy = _alias_fixture(tmp_path)
    scope = analyze.report_scope(str(cfg), str(tasks))
    rows = [_snap_row(tid, canonical, True, 300, "std-new"), _snap_row(tid, legacy, False, 300, "std-legacy")]
    for order in (rows, rows[::-1]):
        with pytest.raises(SystemExit, match="归一化后同一格存在冲突记录"):
            _load_ids(tmp_path, order, canonical, scope)


@pytest.mark.parametrize("new_is_canonical", [True, False])
def test_ds01_newer_regrade_wins_regardless_of_alias_or_row_order(tmp_path, new_is_canonical):
    tasks, cfg, tid, canonical, legacy = _alias_fixture(tmp_path)
    scope = analyze.report_scope(str(cfg), str(tasks))
    newer_sha, newer = (canonical, True) if new_is_canonical else (legacy, False)
    older_sha, older = (legacy, not newer) if new_is_canonical else (canonical, not newer)
    rows = [_snap_row(tid, older_sha, older, 299, "std-old"), _snap_row(tid, newer_sha, newer, 301, "std-new")]
    for order in (rows, rows[::-1]):
        mapped, _ = _load_ids(tmp_path, order, canonical, scope)
        assert len(mapped) == 1
        rec = next(iter(mapped.values()))
        assert rec["pass"] is newer and rec["graded_at"] == 301 and rec["task_sha"] == canonical


def test_ds01_snapshot_export_retains_real_regrade_timestamp(tmp_path):
    tasks, cfg, tid, canonical, legacy = _alias_fixture(tmp_path)
    runs = tmp_path / "runs"
    runs.mkdir()
    rs = [_snap_row(tid, canonical, True, 300, "std-new"), _snap_row(tid, legacy, False, 299, "std-legacy")]
    _rows(runs / "results_std_r0.jsonl", rs)
    out = tmp_path / "exported.json"
    snap = snapshot.export_snapshot(str(runs), "std", str(out), cfg_path=str(cfg), tasks_dir=str(tasks))
    by_rid = {r["rid"]: r for r in snap["records"]}
    assert by_rid and all(r.get("graded_at") is not None for r in snap["records"])
    assert all(by_rid[r["rid"]]["graded_at"] == r["graded_at"] for r in rs if r["rid"] in by_rid)
    _, reloaded = snapshot.load_snapshot_versioned(str(out), expected_arm="std")
    assert all(r["graded_at"] is not None for r in reloaded.values())


# ------------------------------------------------- DS-04 regrade exit code

def _exact_task(root, tid, gold):
    task = root / "tasks" / tid
    (task / "hidden").mkdir(parents=True)
    _write(task / "task.json", {"task_id": tid, "source": "audit", "grader": "exact_int", "prompt": "one"})
    (task / "hidden" / "answer.json").write_text(gold, encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(task)))
    return task, {"arm": "std", "task_id": tid, "task_sha": sha, "rep": 0, "rid": "run-" + tid, "tag": "run-" + tid,
                  "ts": 1, "status": "ok", "graded": True, "wall_s": 1, "detail": {}, "host": "linux"}


def _archive_work(runs, att, answer="1"):
    w = runs / "_logs" / att["rid"] / "work"
    w.mkdir(parents=True)
    (w / "ANSWER.txt").write_text(answer, encoding="utf-8")


def test_ds04_only_missing_archive_still_exits_nonzero_and_preserves_score(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    task, att = _exact_task(tmp_path, "T", '{"answer":1}')
    _rows(runs / "attempts_std_r0.jsonl", [att])
    _archive_work(runs, att)
    _cli("grade_runs.py", "--tasks", task.parent, "--runs", runs)
    result_path = runs / "results_std_r0.jsonl"
    before_rows = [json.loads(x) for x in result_path.read_text(encoding="utf-8").splitlines() if x.strip()]
    before = result_path.read_bytes()
    assert len(before_rows) == 1 and before_rows[0]["pass"] is True and before_rows[0]["graded"] is True
    import shutil
    shutil.rmtree(runs / "_logs" / att["rid"] / "work")
    p = _cli("grade_runs.py", "--tasks", task.parent, "--runs", runs, "--regrade", expected=1)
    assert result_path.read_bytes() == before
    assert "重评有 1 份因答卷归档缺失失败" in p.stdout
    failures = [json.loads(x) for x in (runs / "_regrade_failures.jsonl").read_text(encoding="utf-8").splitlines()]
    assert failures and failures[-1]["reason"] == "work_missing" and failures[-1]["rid"] == att["rid"]
    assert not list(runs.glob("_regrade_backup_*"))


def test_ds04_mixed_batch_fails_overall_but_still_regrades_available_item(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    task_t, att_t = _exact_task(tmp_path, "T", '{"answer":1}')
    task_u = tmp_path / "tasks" / "U"
    (task_u / "hidden").mkdir(parents=True)
    _write(task_u / "task.json", {"task_id": "U", "source": "audit", "grader": "exact_int", "prompt": "two"})
    (task_u / "hidden" / "answer.json").write_text('{"answer":1}', encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(task_u)))
    att_u = {"arm": "std", "task_id": "U", "task_sha": sha, "rep": 0, "rid": "run-U", "tag": "run-U",
             "ts": 1, "status": "ok", "graded": True, "wall_s": 1, "detail": {}, "host": "linux"}
    _rows(runs / "attempts_std_r0.jsonl", [att_t, att_u])
    _archive_work(runs, att_t)
    _archive_work(runs, att_u, "1")
    _cli("grade_runs.py", "--tasks", task_t.parent, "--runs", runs)
    result_path = runs / "results_std_r0.jsonl"
    before = {r["rid"]: r for r in [json.loads(x) for x in result_path.read_text(encoding="utf-8").splitlines() if x.strip()]}
    assert before[att_t["rid"]]["pass"] is True and before[att_u["rid"]]["pass"] is True
    import shutil
    shutil.rmtree(runs / "_logs" / att_t["rid"] / "work")
    p = _cli("grade_runs.py", "--tasks", task_t.parent, "--runs", runs, "--regrade", expected=1)
    after = {r["rid"]: r for r in [json.loads(x) for x in result_path.read_text(encoding="utf-8").splitlines() if x.strip()]}
    assert after[att_t["rid"]] == before[att_t["rid"]] and "work_missing" not in after
    assert after[att_u["rid"]]["pass"] is True and after[att_u["rid"]]["graded_at"] >= before[att_u["rid"]]["graded_at"]
    assert "重评有 1 份因答卷归档缺失失败" in p.stdout
    assert list(runs.glob("_regrade_backup_*"))


# ------------------------------------------------- DS-07 ledger ties

P = {"cache_hit": 1, "cache_miss": 2, "output": 3}


def _tie_load(tmp_path, rs):
    runs = tmp_path / "runs"
    runs.mkdir(parents=True)
    _rows(runs / "results_std_r0.jsonl", rs)
    usage = [{"tag": "u1", "status": 200, "resp_model": "fake", "ts": 100, "dur_s": 1, "prompt_tokens": 100, "completion_tokens": 0},
             {"tag": "u2", "status": 200, "resp_model": "fake", "ts": 101, "dur_s": 1, "prompt_tokens": 1000000, "completion_tokens": 0}]
    _rows(runs / "usage_0.jsonl", usage)
    loaded = analyze.load(str(runs), P)
    rec = next(iter(loaded["std"].values()))
    return copy.deepcopy(rec), analyze.diagnostics(loaded["std"]), analyze.billed_items({("T", "v1")}, analyze.VERSIONED["std"]), copy.deepcopy(analyze.EVIDENCE_CONFLICTS)


def _tie_row(**kw):
    return dict({"arm": "std", "task_id": "T", "task_sha": "v1", "rep": 0, "rid": "same-rid", "tag": "u1",
                 "ts": 100, "graded_at": 111, "status": "ok", "graded": True, "frac": 1, "pass": True,
                 "wall_s": 10, "dimension": "unit", "model": "fake", "host": "linux", "detail": {}}, **kw)


def test_ds07_same_score_different_usage_owner_is_flagged_and_excluded(tmp_path):
    first = _tie_row(tag="u1")
    second = _tie_row(tag="u2")
    a = _tie_load(tmp_path / "a", [first, second])
    b = _tie_load(tmp_path / "b", [second, first])
    for rec, diag, billed, evidence in (a, b):
        assert rec.get("usage_conflict") is True and rec.get("pass") is True
        assert billed == set() and diag["timed_runs"] == 0 and diag["has_api_timing"] is False
        assert any("用量归属" in c["kinds"] for c in evidence)
    assert (a[0]["tag"], a[0]["usage"].get("cost"), a[1]["timed_runs"]) == (b[0]["tag"], b[0]["usage"].get("cost"), b[1]["timed_runs"])


def test_ds07_same_score_different_wall_is_flagged_and_excluded_from_time_only(tmp_path):
    a = _tie_load(tmp_path / "a", [_tie_row(wall_s=10), _tie_row(wall_s=35)])
    b = _tie_load(tmp_path / "b", [_tie_row(wall_s=35), _tie_row(wall_s=10)])
    for rec, diag, billed, evidence in (a, b):
        assert rec.get("timing_conflict") is True and rec["wall_s"] == 10
        assert billed == {("T", "v1")}  # usage is unambiguous; cost/token comparison may still use it
        assert diag["timed_runs"] == 0 and diag["has_api_timing"] is False
        assert any("耗时证据" in c["kinds"] for c in evidence)
    assert a[0]["wall_s"] == b[0]["wall_s"] and a[0]["usage"].get("cost") == b[0]["usage"].get("cost")


def test_ds07_newer_graded_at_is_not_conflicted_with_older_attempt(tmp_path):
    old = _tie_row(tag="u1", graded_at=111, **{"pass": False}, frac=0)
    new = _tie_row(tag="u2", graded_at=112)
    for rs in ([old, new], [new, old]):
        rec, diag, billed, evidence = _tie_load(tmp_path / ("n" + str(len(str(rs))) + str(rs[0]["graded_at"])), rs)
        assert rec["tag"] == "u2" and rec["pass"] is True and rec.get("usage_conflict") is None
        assert not evidence and billed == {("T", "v1")} and diag["has_api_timing"] is True


# ------------------------------------------------- DS-08 clipped API time

@pytest.mark.parametrize("name,wins,reqs,api_want,local_want,timed_want", [
    ("overlap", [[100, 110]], [(100, 5), (102, 3)], 5.0, 5.0, True),
    ("out_of_run_tail", [[100, 110]], [(106, 8)], 4.0, 6.0, True),
    ("out_of_run_head", [[100, 110]], [(97, 5)], 2.0, 8.0, True),
    ("empty_intersection", [[100, 110]], [(112, 3)], 0.0, 10.0, True),
    ("retry_gap", [[100, 104], [120, 126]], [(102, 5), (121, 2)], 4.0, 6.0, True),
    ("retry_bridge", [[100, 104], [120, 126]], [(102, 21), (122, 3)], 7.0, 3.0, True),
    ("legacy_no_windows", None, [(100, 5), (102, 3)], 5.0, 5.0, True),
    ("zero_duration", [[100, 110]], [(105, 0)], 0.0, 10.0, True),
    ("missing_duration", [[100, 110]], [(101, 5), (102, None)], 5.0, 0.0, False),
])
def test_ds08_api_seconds_are_intersected_with_attempt_windows(tmp_path, name, wins, reqs, api_want, local_want, timed_want):
    d = tmp_path / name
    d.mkdir()
    wall = wins[-1][1] - wins[-1][0] if wins else 10
    row = dict(arm="std", task_id="T", task_sha="v1", rep=0, rid="run1", tag="run1", ts=130, status="ok", graded=True,
               detail={}, wall_s=wall, dimension="unit", model="fake", host="linux", **{"pass": True})
    if wins:
        row.update(attempt_windows=wins, attempts_wall_s=[b - a for a, b in wins])
        if wins == [[100, 104], [120, 126]]:
            row["backoff_s"] = 16
    _rows(d / "results_std_r0.jsonl", [row])
    us = []
    for ts, dur in reqs:
        u = {"tag": "run1", "status": 200, "resp_model": "fake", "prompt_tokens": 100, "completion_tokens": 10}
        if ts is not None:
            u["ts"] = ts
        if dur is not None:
            u["dur_s"] = dur
        us.append(u)
    _rows(d / "usage_0.jsonl", us)
    loaded = analyze.load(str(d), P)
    first = next(iter(loaded["std"].values()))
    diag = analyze.diagnostics(loaded["std"])
    assert first["usage"]["api_s"] == pytest.approx(api_want)
    assert diag["has_api_timing"] is timed_want
    assert diag["local_p50"] == pytest.approx(local_want)
    assert first["usage"]["api_time_basis"] == ("attempt_windows" if wins else "legacy_unclipped")


# ------------------------------------------------- DS-09 repricing

def _snapshot_price():
    return {"cache_hit": 2, "cache_miss": 1, "cache_write_5m": 1, "cache_write_1h": 1, "output": 1}


CURRENT_PRICE = {"cache_hit": 1, "cache_miss": 1, "cache_write_5m": 1, "cache_write_1h": 1, "output": 1}


def _reprice_rec(cost=None, tokens=False):
    if tokens:
        usage = {"hit": 1000000, "miss": 0, "out": 0}
        if cost is not None:
            usage["cost"] = cost
    else:
        usage = {"cost": cost} if cost is not None else {}
    return {"usage": usage, "usage_missing": False}


def test_ds09_disjoint_totals_are_not_presented_as_one_conversion():
    snap = {"currency": "$", "pricing": _snapshot_price()}
    records = {("A", "v0", 0): _reprice_rec(cost=7), ("B", "v1", 0): _reprice_rec(tokens=True)}
    repriced, note, recorded = analyze.reprice_snapshot(snap, records, CURRENT_PRICE, "$")
    assert recorded == 7 and repriced[("B", "v1", 0)]["usage"]["cost"] == pytest.approx(1)
    assert "覆盖集合不同" in note and "覆盖 1 条有原账面金额" in note and "其中 0 条也可重算" in note
    assert "重算总额 $1.0000" in note and "→ 按当前价表重算为 $1.0000" not in note


def test_ds09_equal_counts_with_partial_overlap_still_report_separate_coverage():
    snap = {"currency": "$", "pricing": _snapshot_price()}
    records = {("A", "v0", 0): _reprice_rec(cost=7), ("B", "v1", 0): _reprice_rec(tokens=True),
               ("C", "v2", 0): _reprice_rec(cost=5, tokens=True)}
    repriced, note, recorded = analyze.reprice_snapshot(snap, records, CURRENT_PRICE, "$")
    assert recorded == 12 and repriced[("C", "v2", 0)]["usage"]["cost"] == pytest.approx(1)
    assert "覆盖集合不同" in note and "覆盖 2 条有原账面金额" in note and "其中 1 条也可重算" in note
    assert "覆盖 2 条有完整 Token 分类且重算成功" in note and "其中 1 条也有原账面金额" in note


def test_ds09_full_same_coverage_keeps_conversion_arrow():
    snap = {"currency": "$", "pricing": _snapshot_price()}
    records = {("A", "v0", 0): _reprice_rec(cost=7, tokens=True), ("B", "v1", 0): _reprice_rec(cost=3, tokens=True)}
    repriced, note, recorded = analyze.reprice_snapshot(snap, records, CURRENT_PRICE, "$")
    assert recorded == 10 and sum(r["usage"]["cost"] for r in repriced.values()) == pytest.approx(2)
    assert "→ 按当前价表重算为 $2.0000；两端覆盖同一组 2 条记录" in note


# ------------------------------------------------- DS-10 scorecard cost intervals

def _scorecard_case(tmp_path, std_costs, ptc_costs):
    cfg = tmp_path / "cfg.json"
    config = {"currency": "USD", "pricing_usd_per_mtok": {"cache_hit": 1, "cache_miss": 2, "output": 1},
              "arms": {"std": {}, "ptc": {}}, "model": "fake", "final_stage": "stage1",
              "stages": {"stage1": {"rep_from": 0, "rep_to": 1}}}
    ids = [f"know-synth-{i}" for i in range(len(std_costs))]
    suite = tmp_path / "suite.json"
    _write(suite, {"task_ids": ids})
    _write(cfg, config)
    rs, us = [], []
    for arm, costs in (("std", std_costs), ("ptc", ptc_costs)):
        for i, tokens in enumerate(costs):
            tag = f"{arm}-{i}"
            rs.append({"arm": arm, "task_id": f"know-synth-{i}", "task_sha": f"v{i}", "rep": 0, "rid": tag, "tag": tag,
                       "ts": 200 + i, "graded_at": 300 + i, "status": "ok", "graded": True, "frac": 1, "pass": True,
                       "host": "linux", "model": "fake", "wall_s": 8, "unverified": False, "resampled": 0,
                       "grading_id": "g", "plan": provenance.plan_stamp(config, ids),
                       "experiment": {"id": "x", "environment_id": "e", "dsh_version": "v", "model": "fake"}})
            us.append({"tag": tag, "ts": 200 + i, "dur_s": 1, "status": 200, "resp_model": "fake",
                       "prompt_tokens": tokens, "completion_tokens": 0})
    _rows(tmp_path / "results_all.jsonl", rs)
    _rows(tmp_path / "usage_fake.jsonl", us)
    _cli("scorecard.py", "--runs", tmp_path, "--config", cfg, "--suite", suite, "--out", tmp_path / "card", timeout=90)
    out = json.loads((tmp_path / "card.json").read_text(encoding="utf-8"))
    return out, (tmp_path / "card.md").read_text(encoding="utf-8")


def test_ds10_normal_cost_interval_is_finite_and_comparable(tmp_path):
    out, _ = _scorecard_case(tmp_path, [1000000, 1000000], [500000, 500000])
    c = out["cost"]["ptc"]
    assert c["cost_ratio"] == pytest.approx(.5) and c["value_index"] == pytest.approx(2)
    assert c["cost_ci"] == pytest.approx([.5, .5]) and c["cost_ci_info"]["finite"] == 10000
    assert c["cost_ci_info"]["positive_over_zero"] == c["cost_ci_info"]["zero_over_zero"] == 0


def test_ds10_zero_baseline_is_reported_not_silently_omitted(tmp_path):
    out, md = _scorecard_case(tmp_path, [0, 0], [500000, 500000])
    c = out["cost"]["ptc"]
    assert c["cost_ratio"] is None and c["cost_ratio_display"] == "+∞" and c["value_index"] is None
    assert c["cost_ci_info"]["finite"] == 0 and c["cost_ci_info"]["positive_over_zero"] == 10000
    assert c["cost_ci_display"] == "[+∞, +∞]" and "| 费用比（÷标准） | | 1.00 | +∞ |" in md
    assert any("分母为 0 且分子为正" in n for n in out["notes"])


def test_ds10_mixed_zero_baseline_marks_unbounded_interval_and_no_value_index(tmp_path):
    out, md = _scorecard_case(tmp_path, [0, 1000000], [500000, 500000])
    c = out["cost"]["ptc"]
    assert c["cost_ratio"] == pytest.approx(1) and c["value_index"] is None
    assert c["cost_ci"][0] == pytest.approx(.5) and c["cost_ci"][1] is None
    assert c["cost_ci_info"]["finite"] > 0 and c["cost_ci_info"]["positive_over_zero"] > 0 and c["cost_ci_info"]["zero_over_zero"] == 0
    assert c["cost_ci_display"] == "[0.50, +∞]" and "| 费用比区间（重抽） | | - | [0.50, +∞] |" in md
    assert any("不能当作有限区间" in n for n in out["notes"])


def test_ds10_zero_over_zero_draws_mark_interval_unestimable(tmp_path):
    out, md = _scorecard_case(tmp_path, [0, 1000000], [0, 500000])
    c = out["cost"]["ptc"]
    assert c["cost_ratio"] == pytest.approx(.5) and c["value_index"] is None
    assert c["cost_ci"] == [None, None] and c["cost_ci_display"] == "不可估计（重抽含 0/0）"
    assert c["cost_ci_info"]["finite"] > 0 and c["cost_ci_info"]["zero_over_zero"] > 0
    assert "不可估计（重抽含 0/0）" in md and any("0/0 未定义" in n for n in out["notes"])
    assert out["cost"]["ptc"]["cost_ratio"] is not None  # descriptive point ratio remains numeric, inference is withheld


# ------------------------------------------------- DS-02 conflict propagation into scorecard

def _conflict_case(tmp_path, reverse):
    cfg = tmp_path / "cfg.json"
    _write(cfg, {"currency": "USD", "pricing_usd_per_mtok": {"cache_hit": 1, "cache_miss": 2, "output": 1}})
    rs, us = [], []
    for arm in ("std", "ptc"):
        for i in range(6):
            passed = arm == "ptc" or i == 5
            tag = f"{arm}-{i}"
            r = {"arm": arm, "task_id": f"know-synth-{i}", "task_sha": f"v{i}", "rep": 0, "rid": tag, "tag": tag,
                 "ts": 200 + i, "graded_at": 300 + i, "status": "ok", "graded": True, "frac": int(passed), "pass": passed,
                 "host": "linux", "model": "fake", "wall_s": 8}
            if arm == "ptc" and i == 0:
                conflict = dict(r, **{"pass": False}, frac=0)
                rs.extend([conflict, r] if reverse else [r, conflict])
            else:
                rs.append(r)
            u = {"tag": tag, "ts": 200 + i, "dur_s": 1, "status": 200, "resp_model": "fake",
                 "prompt_tokens": 1000000 if arm == "std" else 500000, "completion_tokens": 0}
            us.append(u)
    _rows(tmp_path / "results_all.jsonl", rs)
    _rows(tmp_path / "usage_fake.jsonl", us)
    _cli("analyze.py", "--runs", tmp_path, "--config", cfg, "--out", tmp_path / "report.md", "--json-out", tmp_path / "report.json", timeout=90)
    _cli("scorecard.py", "--runs", tmp_path, "--config", cfg, "--out", tmp_path / "card", timeout=90)
    return (json.loads((tmp_path / "report.json").read_text(encoding="utf-8")),
            json.loads((tmp_path / "card.json").read_text(encoding="utf-8")),
            (tmp_path / "card.md").read_text(encoding="utf-8"))


@pytest.mark.parametrize("reverse", [False, True])
def test_ds02_scorecard_warns_and_suppresses_conflicted_arm_inference(tmp_path, reverse):
    main, card, md = _conflict_case(tmp_path, reverse)
    assert len(main["meta"]["score_conflicts"]) == 1 and main["meta"]["score_conflicts"][0]["arm"] == "ptc"
    assert main["paired"][0]["non_inferior"] != "是"
    assert any("评分矛盾" in n and "无法确定应采信哪条" in n for n in card["notes"])
    assert "评分矛盾" in md
    for _axis, info in card["result"]["delta_info"]["ptc"].items():
        assert info["ci"] is None and info["cluster_ci"] is None and info["p"] is None and info["p_adj"] is None
        assert info["paired_inference"] is False and info["inference_blocked_by"] == "score_conflict"
    c = card["cost"]["ptc"]
    assert c["value_index"] is None and c["cost_ratio"] == pytest.approx(.5)
    assert "不作配对推断" in md


def test_ds02_conflicted_baseline_also_blocks_candidate_inference(tmp_path):
    cfg = tmp_path / "cfg.json"
    _write(cfg, {"currency": "USD", "pricing_usd_per_mtok": {"cache_hit": 1, "cache_miss": 2, "output": 1}})
    rs = []
    for i in range(3):
        r = {"arm": "std", "task_id": f"know-synth-{i}", "task_sha": f"v{i}", "rep": 0, "rid": f"s{i}", "tag": f"s{i}",
             "ts": 10, "graded_at": 20, "status": "ok", "graded": True, "frac": 1, "pass": True, "host": "linux", "model": "fake"}
        if i == 0:
            rs.append(dict(r, **{"pass": False}, frac=0))
        rs.append(r)
        rs.append(dict(r, arm="ptc", rid=f"p{i}", tag=f"p{i}"))
    _rows(tmp_path / "results_all.jsonl", rs)
    _cli("scorecard.py", "--runs", tmp_path, "--config", cfg, "--out", tmp_path / "card", timeout=90)
    card = json.loads((tmp_path / "card.json").read_text(encoding="utf-8"))
    assert any("臂 std" in n and "评分矛盾" in n for n in card["notes"])
    for info in card["result"]["delta_info"]["ptc"].values():
        assert info["paired_inference"] is False and info["ci"] is None and info["p"] is None
    assert "ptc" in card["inference_suppressed_arms"]
