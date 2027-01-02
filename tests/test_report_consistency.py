"""Regression checks for stage/model evidence, frozen billing, and report projections."""
import json
from pathlib import Path
import runpy
import sys

import pytest

BENCH = Path(__file__).resolve().parents[1] / "bench"
sys.path.insert(0, str(BENCH))
import analyze, grade_runs, provenance, request_quality, scorecard, snapshot  # noqa: E402


def ledger(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf8")


def sample(root, arms=("std", "B"), **options):
    cfg = dict(base_arm="std", model="m", final_stage="stage1", arms={arm: {} for arm in arms},
               stages={"stage1": {"rep_from": 0, "rep_to": 1}}, **options)
    ids = [f"T{i}" for i in range(32)]
    (root / "suite.json").write_text(json.dumps({"task_ids": ids}), encoding="utf8")
    (root / "cfg.json").write_text(json.dumps(cfg), encoding="utf8")
    plan = provenance.plan_stamp(cfg, ids)
    exp = dict(id="test", environment_id="e", dsh_version="1.0.0", model="m",
               model_version_expected=cfg.get("model_version_expected"))
    rows, usage = [], []
    for arm in arms:
        for tid in ids:
            tag = f"{arm}-{tid}"
            rows.append(dict(arm=arm, task_id=tid, task_sha="v1", grading_id="g", host="windows",
                             rid="id-" + tag, tag=tag, rep=0, model="m", experiment=exp, plan=plan,
                             ts=1, status="ok", graded=True, unverified=False, resampled=0,
                             wall_s=2, **{"pass": True}))
            usage.append(dict(tag=tag, status=200, resp_model="m", dur_s=1, input_tokens=10, output_tokens=0))
    return rows, usage


def freeze(root):
    return snapshot.export_snapshot(root, "std", root / "base.json", root / "cfg.json", str(root / "suite.json"))


def reports(root, monkeypatch, *, replay=False):
    flags = ["--config", root / "cfg.json", "--suite", root / "suite.json", "--runs", root]
    if replay:
        flags += ["--baseline", root / "base.json"]
    monkeypatch.setattr(sys, "argv", list(map(str, ["analyze", *flags, "--out", root / "report.md",
                                                        "--json-out", root / "report.json"])))
    analyze.main()
    monkeypatch.setattr(sys, "argv", list(map(str, ["scorecard", *flags, "--out", root / "card"])))
    monkeypatch.setattr(scorecard, "plot", lambda *args: None)
    assert scorecard.main() == 0
    report = json.loads((root / "report.json").read_bytes())
    card = json.loads((root / "card.json").read_bytes())
    pair = next(p for p in report["paired"] if p["arm"] == "B")
    standard = next(r for r in report["overview"] if r["arm"] == "std")
    assert ("B" in card["inference_suppressed_arms"]) == bool(pair["design_issues"])
    return pair, card, standard


@pytest.mark.parametrize("case", ["different", "unnamed", "missing", "valid", "timeout", "lost_ok", "lost_timeout"])
def test_pending_peer_model_matches_error_rate_scope(tmp_path, monkeypatch, case):
    rows, usage = sample(tmp_path, ("std", "B", "C"), model_version_expected="m")
    peer = rows[-32:]
    if case == "different":
        usage[-1]["resp_model"] = "other"
    if case == "unnamed":
        del usage[-1]["resp_model"]
    if case in ("timeout", "missing", "lost_ok", "lost_timeout"):
        usage.pop()
        if case in ("timeout", "lost_timeout"):
            peer[-1]["status"] = "timeout"
    if case.startswith("lost_"):
        result = grade_runs.grade_one(peer[-1], tmp_path / "tasks", tmp_path)
        assert result["status"] == "work_missing"
        ledger(tmp_path / "results_C.jsonl", [result])
    # Each variant passes the numeric threshold (2/101). Only the model evidence differs.
    extra = [dict(u, status=503) for u in usage[:2]] + usage[64:64 + (99 - len(usage))]
    ledger(tmp_path / "results_data.jsonl", rows[:-32])
    ledger(tmp_path / "attempts_C.jsonl", peer)
    ledger(tmp_path / "usage_data.jsonl", usage + extra)
    accepted = case in ("valid", "timeout", "lost_timeout")
    pair, card, _ = reports(tmp_path, monkeypatch)
    assert (pair["non_inferior"] == "是") is accepted
    assert ("服务端模型" in str(pair["design_issues"])) is (not accepted)
    assert (card["cost"]["B"]["value_index"] is not None) is accepted
    snap = freeze(tmp_path)
    assert all("pass" not in peer and "detail" not in peer for peer in snap["stage_peers"])
    # Retain only the candidate and the frozen JSON. No fresh rows from C are available.
    (tmp_path / "attempts_C.jsonl").unlink()
    (tmp_path / "results_C.jsonl").unlink(missing_ok=True)
    ledger(tmp_path / "results_data.jsonl", rows[32:64])
    ledger(tmp_path / "usage_data.jsonl", usage[32:64])
    frozen, card, _ = reports(tmp_path, monkeypatch, replay=True)
    assert frozen["design_issues"] == pair["design_issues"]
    assert (card["cost"]["B"]["value_index"] is not None) is accepted


def test_peer_model_check_does_not_cross_stage_or_item_version(tmp_path):
    rows, _ = sample(tmp_path, ("std", "B", "C"))
    plan = rows[0]["plan"]
    plan["final_stage"] = "stage2"
    for spans in plan["schedule"].values():
        spans.append(["stage2", 1, 2])
    r = dict(rows[0], served_models=["v1"])
    peer = request_quality.evidence("C", dict(rows[-32], served_models=["v2"]))

    def issues(**changes):
        return request_quality.stage_issues({"std": [r]}, ["std"], peers=[dict(peer, **changes)])

    assert "服务端模型" in str(issues())
    assert not issues(stage="stage2", rep=1)
    # 同一遍次仍属于原阶段，单改阶段名或计划摘要是冲突。
    assert "计划冲突" in str(issues(stage="stage2"))
    assert "计划冲突" in str(issues(plan_id="outside"))
    assert not issues(experiment_id="another")
    assert not issues(task_sha="v2")
    assert not issues(served_model="v1")


def test_legacy_peer_requires_live_confirmation_or_fresh_snapshot(tmp_path):
    rows, _ = sample(tmp_path, ("std", "B", "C"))
    selected = {"std": [dict(rows[0], served_models=["v1"])]}
    current = request_quality.evidence("C", dict(rows[-32], served_models=["v1"]))
    old = {k: v for k, v in current.items() if k not in ("model_unconfirmed", "served_model")}
    assert request_quality.stage_issues(selected, ["std"], peers=[old])
    for both in ([current, old], [old, current]):
        assert not request_quality.stage_issues(selected, ["std"], peers=both)


@pytest.mark.parametrize("change", [{"status": "timeout"}, {"task_sha": "other"}])
@pytest.mark.parametrize("keep_score", [False, True])
def test_frozen_baseline_cannot_hide_conflicting_original(tmp_path, monkeypatch, change, keep_score):
    rows, usage = sample(tmp_path)
    records = tmp_path / "results_data.jsonl"
    ledger(records, rows)
    ledger(tmp_path / "usage_data.jsonl", usage)
    freeze(tmp_path)
    if not keep_score:
        ledger(records, rows[32:])
    ledger(tmp_path / "attempts_std.jsonl", [dict(rows[0], **change)])
    pair, card, _ = reports(tmp_path, monkeypatch, replay=True)
    assert next(iter(change)) in str(pair["design_issues"])
    assert pair["non_inferior"] != "是" and card["cost"]["B"]["value_index"] is None


def test_frozen_peer_requires_evidence_for_an_ok_exit(tmp_path, monkeypatch):
    rows, usage = sample(tmp_path, ("std", "B", "C"))
    rows[-1]["status"] = "timeout"
    records, requests = tmp_path / "results_data.jsonl", tmp_path / "usage_data.jsonl"
    ledger(records, rows)
    ledger(requests, usage[:-1])
    snap = freeze(tmp_path)
    ledger(records, rows[32:64])
    ledger(requests, usage[32:64])
    pair, _, _ = reports(tmp_path, monkeypatch, replay=True)
    assert pair["non_inferior"] == "是"
    peer = next(p for p in snap["stage_peers"] if p["tag"] == rows[-1]["tag"])
    assert peer["attempt_status"] == "timeout" and not peer["requests"]
    peer["attempt_status"] = "ok"
    (tmp_path / "base.json").write_text(json.dumps(snap), encoding="utf8")
    pair, card, _ = reports(tmp_path, monkeypatch, replay=True)
    assert "成功响应" in str(pair["design_issues"]) and card["cost"]["B"]["value_index"] is None


@pytest.mark.parametrize("case", ["extra", "marker", "unrelated", "no_baseline"])
def test_replay_compares_exact_matching_baseline_usage(tmp_path, monkeypatch, case):
    rows, usage = sample(tmp_path)
    records = tmp_path / "results_data.jsonl"
    ledger(records, rows)
    ledger(tmp_path / "usage_data.jsonl", usage)
    freeze(tmp_path)
    saved = (tmp_path / "base.json").read_bytes()
    if case == "no_baseline":
        ledger(records, rows[32:])
        ledger(tmp_path / "usage_data.jsonl", usage[32:])
    elif case == "unrelated":
        # A different answer for the same cell cannot replace the frozen answer.
        ledger(records, [dict(rows[0], rid="fresh", **{"pass": False}), *rows[1:]])
        ledger(tmp_path / "usage_extra.jsonl", [dict(tag=usage[0]["tag"], status=503)] * 2)
    elif case == "extra":
        ledger(tmp_path / "usage_extra.jsonl", [dict(tag=usage[0]["tag"], status=503)] * 2)
    else:
        ledger(tmp_path / "usage_data.jsonl.errors.jsonl", [{"tag": usage[0]["tag"]}])
    pair, card, standard = reports(tmp_path, monkeypatch, replay=True)
    accepted = case in ("unrelated", "no_baseline")
    assert (pair["non_inferior"] == "是") is accepted
    assert ("写入失败" in str(pair["design_issues"])) is (not accepted)
    assert ("重新导出快照" in str(card["notes"])) is (not accepted)
    assert standard["usage_ok"] == pair["cost_n_items"] == (32 if accepted else 31)
    assert (card["cost"]["B"]["value_index"] is not None) is accepted
    assert pair["delta_pp"] == 0 and pair["n_items"] == 32
    assert (tmp_path / "base.json").read_bytes() == saved


@pytest.mark.parametrize("known, expected", [
    ({}, (10000, 0)),
    ({"ephemeral_5m_input_tokens": 6000}, (6000, 4000)),
    ({"ephemeral_5m_input_tokens": 0}, (0, 10000)),
    ({"ephemeral_1h_input_tokens": 4000}, (6000, 4000)),
    ({"ephemeral_1h_input_tokens": 4000, "ephemeral_5m_input_tokens": 6000}, (6000, 4000)),
    ({"ephemeral_1h_input_tokens": 4000, "ephemeral_5m_input_tokens": 1000}, None),
])
def test_messages_ttl_residual(known, expected):
    u = analyze.usage_token_counts(dict(input_tokens=0, output_tokens=0, cache_creation=known,
                                        cache_creation_input_tokens=10000))
    if expected is None:
        assert u is None
    else:
        assert (u["write_5m"], u["write_1h"]) == expected
        price = dict(analyze.PRICE_DEFAULT, cache_write_5m=3, cache_write_1h=10)
        assert analyze.reprice_usage(u, price)["cost"] == (3 * expected[0] + 10 * expected[1]) / 1e6


def test_wall_conflicts_excluded_from_overview_and_pairs(tmp_path, monkeypatch):
    rows, usage = sample(tmp_path)
    ledger(tmp_path / "results_data.jsonl", [*rows, dict(rows[0], wall_s=1800)])
    ledger(tmp_path / "usage_data.jsonl", usage)
    freeze(tmp_path)
    for replay in (False, True):
        pair, _, standard = reports(tmp_path, monkeypatch, replay=replay)
        assert standard["wall_ok"] == pair["wall_n_items"] == 31
        assert standard["wall_h"] is None and "31/32" in standard["wall_display"]
        assert pair["cost_n_items"] == 32 and pair["non_inferior"] == "是"


@pytest.mark.parametrize("positive", [0, 1, 5])
def test_card_interval_uses_actual_percentile(tmp_path, monkeypatch, positive):
    rows, usage = sample(tmp_path)
    for row in usage[positive:32]:
        row["input_tokens"] = 0
    ledger(tmp_path / "results_data.jsonl", rows)
    ledger(tmp_path / "usage_data.jsonl", usage)
    pair, card, _ = reports(tmp_path, monkeypatch)
    cost = card["cost"]["B"]
    assert cost["cost_ci_info"]["positive_over_zero"] > 0
    info = cost["cost_ci_info"]
    assert f"{info['positive_over_zero'] / info['draws']:.2%}" in str(card["notes"])
    assert cost["value_index"] is None
    assert cost["cost_ci_display"] == pair["cost_ci_display"]
    assert ("+∞" in cost["cost_ci_display"]) is (positive <= 1)
    if positive == 5:
        assert cost["cost_ci"][1] == pytest.approx(32)
        assert "不能当作有限区间" not in str(card["notes"])


@pytest.mark.parametrize("mode", ["unfinished", "truncated", "non_object"])
def test_power_and_difficulty_check_pre_ledger(tmp_path, monkeypatch, mode):
    rows, usage = sample(tmp_path)
    ledger(tmp_path / "results_data.jsonl", rows)
    ledger(tmp_path / "usage_data.jsonl", usage)
    pre = tmp_path / "pre"
    pre.mkdir()
    file = pre / "results_std.jsonl"
    ledger(file, rows[:32])
    assert len(analyze.pre_pass_rates(pre)) == 32
    if mode == "unfinished":
        ledger(pre / "_map.jsonl", [dict(experiment_id="test", arm="std", task_id="T0", rid="new", rep=0)])
        message = "登记"
    else:
        with file.open("ab") as out:
            out.write(b'{"task_id":' if mode == "truncated" else b'[]\n')
        message = "损坏"
        with pytest.raises(SystemExit, match=message):
            analyze.pre_pass_rates(file)
        with pytest.raises(SystemExit, match=message):
            analyze.pre_pass_rates(str(pre / "results_*.jsonl"))
    monkeypatch.setattr(sys, "argv", ["sample_size", "--pre", str(pre), "--sims", "1"])
    with pytest.raises(SystemExit, match=message):
        runpy.run_path(str(BENCH / "sample_size.py"), run_name="__main__")
    monkeypatch.setattr(sys, "argv", ["scorecard", "--runs", str(tmp_path), "--config", str(tmp_path / "cfg.json"),
                                     "--suite", str(tmp_path / "suite.json"), "--pre", str(pre),
                                     "--weighting", "difficulty", "--out", str(tmp_path / "card")])
    with pytest.raises(SystemExit, match=message):
        scorecard.main()
    assert not (tmp_path / "card.json").exists()


@pytest.mark.parametrize("count", [1, 8])
def test_scorecard_plot_fits_holm_caption_and_renders_scores(tmp_path, monkeypatch, count):
    pytest.importorskip("matplotlib")
    from matplotlib.figure import Figure

    ids = (["external"] if count == 1 else [prefix + "0" for _, _, prefix in scorecard.AXES[:count]])
    scores = {arm: dict.fromkeys(ids, value) for arm, value in [("std", 1), ("B", .75)]}
    result = scorecard.compute(scores, {}, "std", n_boot=12, adjust="holm", external=count == 1)
    seen = []
    original = Figure.savefig

    def save(fig, *args, **kwargs):
        original(fig, *args, **kwargs)
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        plot, delta = fig.axes
        box = delta.xaxis.get_label().get_window_extent(renderer)
        assert 0 <= box.x0 < box.x1 <= fig.bbox.width
        assert delta.legend_.get_window_extent(renderer).y1 < box.y0
        if count == 1:
            assert [bar.get_width() for bar in plot.patches] == [100, 75]
            assert {item.get_text() for item in plot.texts} == {"100.0", "75.0"}
        seen.append(count)

    monkeypatch.setattr(Figure, "savefig", save)
    scorecard.plot(result, "std", tmp_path / "card.png")
    assert seen == [count]
