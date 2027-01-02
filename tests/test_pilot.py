"""DSH 固定套件预跑、报告与多工具响应的回归。"""

import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import analyze
import external_suite
import grade_runs
import pilot
import usage_proxy


def dump(path, items):
    path.write_text("".join(json.dumps(r) + "\n" for r in items), encoding="utf8")


def fixture(tmp_path):
    tid = "know-case-lab-1214"
    tdir = ROOT / "tasks" / tid
    task = external_suite.load_task_dir(tdir)
    suite = tmp_path / "small.json"
    suite.write_text(json.dumps({"task_ids": [tid]}), encoding="utf8")
    cfg = json.loads((ROOT / "config.example.json").read_bytes())
    cfg["base_arm"] = "test"
    cfg["arms"]["test"] = cfg["arms"].pop("std")
    cfg["stages"]["stage1"]["arms"] = ["test", "ptc"]
    cfg["stages"]["stage2"]["arms"] = ["test", "ptc"]
    cfg["model_version_expected"] = "mock-1214"
    cfg["pricing_cny_per_mtok"] = {"cache_miss": 2, "cache_hit": 0.04, "output": 8}
    sha = external_suite.task_fingerprint(task)
    gid = grade_runs._expected_grading_id(str(tdir))
    exp = {"id": "primary", "model": cfg["model"], "model_version_expected": cfg["model_version_expected"]}
    rows = [
        {
            "rid": str(i),
            "task_id": tid,
            "arm": "test",
            "task_sha": sha,
            "grading_id": gid,
            "host": "windows",
            "experiment": exp,
            "model": cfg["model"],
            "pass": i == 0,
            "rep": i,
            "ts": 1,
            "wall_s": 42,
            "status": "ok",
            "graded": True,
            "unverified": False,
            "resampled": 0,
        }
        for i in range(2)
    ]
    usage = [
        {
            "tag": str(i),
            "status": 200,
            "resp_model": "mock-1214",
            "tool_calls": 1 + i,
            "input_tokens": 1000000,
            "output_tokens": 1000000,
        }
        for i in range(2)
    ]

    def report(experiment=None):
        path = tmp_path / "cfg.json"
        path.write_text(json.dumps(cfg), encoding="utf8")
        dump(tmp_path / "results_test.jsonl", rows)
        dump(tmp_path / "usage_test.jsonl", usage)
        return pilot.report(cfg, str(path), str(tmp_path), str(ROOT / "tasks"), str(suite), experiment)

    return cfg, rows, usage, report


def test_verified_old_calibration_and_current_grades_can_share_a_pilot(tmp_path):
    cfg, rows, usage, report = fixture(tmp_path)
    task = ROOT / "tasks" / rows[0]["task_id"]
    rows[0]["grading_id"] = grade_runs._expected_grading_id(task, calibration_role="main")
    assert rows[0]["grading_id"] and rows[0]["grading_id"] != rows[1]["grading_id"]
    assert report()["pass_rate"] == 0.5
    assert analyze.pre_pass_rates(tmp_path)[rows[0]["task_id"]][1] == [True, False]
    key = rows[0]["task_id"], rows[0]["task_sha"]
    maps = [{(*key, 0): row} for row in rows]
    assert analyze.compatible_items(*maps) == {key}
    assert not analyze.compatible_items(*[{(key[0], "other", 0): row} for row in rows])
    rows[0]["grading_id"] = "other"
    report()
    assert not analyze.compatible_items(*maps)
    with pytest.raises(SystemExit, match="多套评分标准"):
        analyze.pre_pass_rates(tmp_path)


def test_only_baseline_complete_grid_and_schedule(tmp_path):
    cfg, rows, usage, report = fixture(tmp_path)
    rows.extend(
        [
            dict(rows[0], arm="ptc", rid="candidate", experiment={"id": "other"}),
            dict(rows[1], task_sha="old", rid="old", ts=8),
        ]
    )
    r = report()
    assert not r["warnings"] and r["pass_rate"] == 0.5
    assert r["groups"] == {"有对有错": 1} and r["n_clusters"] == 1
    assert r["formal_cells"] == 10 and r["projected_cost"] == 100
    assert r["multi_tool_rate"] == 0.5 and r["max_tool_batch"] == 2
    cfg["final_stage"] = "stage2"
    assert report()["projected_cost"] == 160
    cfg["stages"]["stage2"]["rep_from"] = 2
    with pytest.raises(SystemExit, match="重叠"):
        report()


@pytest.mark.parametrize(
    "patch",
    [
        {"status": "provider_error"},
        {"status": "work_missing"},
        {"graded": False},
        {"detail": {"high_trust": False}},
        {"detail": {"grader_error": "broken"}},
        {"resampled": 1},
        {"unverified": True},
        {"grading_id": "stale"},
        {"task_sha": "stale"},
        {"leak_suspect": True},
        {"host": "other"},
        {"model": "moved"},
        {"rep": 2},
    ],
)
def test_invalid_records_never_become_zero_or_price_estimates(tmp_path, patch):
    _, rows, _, report = fixture(tmp_path)
    rows[1].update(patch)
    r = report()
    assert r["warnings"] and r["pass_rate"] is None and r["projected_cost"] is None


def test_pending_attempt_masks_old_grade(tmp_path):
    _, rows, _, report = fixture(tmp_path)
    dump(tmp_path / "attempts_test.jsonl", [dict(rows[1], rid="new", ts=3)])
    r = report()
    assert r["valid_cells"] == 0 and r["groups"] == {"待核查": 1}
    assert "pending" in r["items"][0]["issues"]


def test_failure_counts_but_missing_tokens_cannot_project(tmp_path):
    _, rows, usage, report = fixture(tmp_path)
    rows[0]["status"] = "timeout"
    usage[0].pop("output_tokens")
    r = report()
    assert r["pass_rate"] == 0 and r["groups"] == {"有运行失败": 1}
    assert r["billed_tasks"] == 0 and r["projected_cost"] is None
    assert r["items"][0]["failures"] == {"timeout": 1}


def test_mixed_served_models_and_multiple_experiments(tmp_path):
    _, rows, usage, report = fixture(tmp_path)
    usage[1]["resp_model"] = "other"
    rows.append(dict(rows[0], rid="new", experiment={"id": "z"}))
    with pytest.raises(SystemExit, match="多个实验"):
        report()
    r = report("primary")
    assert r["pass_rate"] is None and r["projected_cost"] is None and len(r["served_models"]) == 2


def test_duplicate_answers_and_unmatched_usage(tmp_path):
    _, rows, usage, report = fixture(tmp_path)
    rows.append(dict(rows[1], rid="other", ts=2))
    assert report()["groups"] == {"待核查": 1}
    rows.pop()
    rows.append(dict(rows[0], arm="other"))
    assert report()["projected_cost"] is None


def test_single_run_and_empty_ledger(tmp_path):
    cfg, rows, _, report = fixture(tmp_path)
    cfg["pre_repeats"] = 1
    rows.pop()
    assert report()["groups"] == {"仅一遍": 1}
    rows.clear()
    r = report()
    assert r["groups"] == {"待核查": 1} and r["pass_rate"] is None


def test_tool_response_observation(tmp_path):
    _, _, usage, report = fixture(tmp_path)
    usage.extend(
        [
            dict(usage[1], status=503),
            dict(usage[1], incomplete=True),
            dict(usage[1], multiple_choices=True),
            dict(usage[1], status=None),
            dict(usage[1], tool_calls=0),
        ]
    )
    r = report()
    assert r["tool_turns"] == 2 and r["multi_tool_turns"] == 1
    assert analyze.tool_batches([{"usage": {"requests": 3, "tool_calls": 4}}])["multi_tool_rate"] is None
    acc = {}
    for i in [0, 0, 1, 1]:
        usage_proxy.extract_usage({"choices": [{"delta": {"tool_calls": [{"index": i}]}}]}, acc)
    assert acc["_tool_idx"] == {0, 1}
    acc = {}
    usage_proxy.extract_usage(
        {"type": "message", "content": [{"type": k} for k in ["tool_use", "text", "tool_use"]]}, acc
    )
    assert acc["_tool_idx"] == {0, 2}
    acc = {}
    usage_proxy.extract_usage({"choices": [{"index": 0}, {"index": 1}]}, acc)
    assert acc["multiple_choices"]


def test_discrimination_includes_only_aligned_items():
    a = dict(p=1, z=0, t=0.5, h=1, l=0.2, partial=0.3)
    b = dict(p=1, z=0, t=0.5, h=0.2, l=0.6, partial=0.7)
    assert analyze.paired_outcomes(set(a) - {"partial"}, a, b) == {
        "n": 5,
        "both_perfect": 1,
        "both_zero": 1,
        "mixed_tie": 1,
        "higher": 1,
        "lower": 1,
    }
