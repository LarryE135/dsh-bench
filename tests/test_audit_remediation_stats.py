"""审计修复回归：统计、报告与离线演练（S-F1 消费侧 / S-F2 / S-F3 / S-F4 / S-F5）。

每个用例对应一条修复：把修复撤掉（例如把 html_report 改回串行替换、删掉最小样本门禁、
去掉缺 dimension 的兜底、删掉演练的 non_inferior 实际值断言），对应用例就会失败。
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
MOCK = BENCH / "mock"
for p in (str(BENCH), str(MOCK)):
    if p not in sys.path:
        sys.path.insert(0, p)
import analyze  # noqa: E402
import html_report  # noqa: E402
import rehearse  # noqa: E402
import scorecard  # noqa: E402

PAYLOAD_RE = re.compile(r'id="report-data" type="application/json">(.*?)</script>', re.S)


def _write_jsonl(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


def _row(arm, tid, rep=0, ok=True, ts=1.0, **extra):
    rid = f"{arm}-{tid}-{rep}"
    base = {"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True, "ts": ts, "pass": ok,
            "status": "ok", "wall_s": 1.0, "dimension": "audit", "detail": {}, "task_sha": "v1", "model": "m"}
    base.update(extra)
    return base


def _analyze(tmp_path, *extra, cwd=None):
    out = tmp_path / "report.json"
    md = tmp_path / "report.md"
    p = subprocess.run([sys.executable, str(BENCH / "analyze.py"), "--runs", str(tmp_path), "--json-out", str(out),
                        "--out", str(md), "--config", str(tmp_path / "no-config.json"), *map(str, extra)],
                       capture_output=True, encoding="utf-8", errors="replace", cwd=cwd)
    assert p.returncode == 0, (p.stdout[-3000:], p.stderr[-3000:])
    return json.loads(out.read_text(encoding="utf-8")), md.read_text(encoding="utf-8")


# ---------------------------------------------------------------- S-F2 HTML 占位符单次替换

def test_sf2_title_with_placeholders_is_not_reexpanded():
    title = "模型 __DATA_JSON__ 与 __TITLE__ 与 </title><script>alert(1)</script>"
    data = {"meta": {"warnings": ["__TITLE__", "__DATA_JSON__"], "model": "__DATA_JSON__"}, "paired": []}
    doc = html_report.render_html(data, None, title=title)
    m = re.search(r"<title>(.*?)</title>", doc, re.S)
    assert m
    assert m.group(1) == html_report.html.escape(title, quote=True)
    # 旧实现的串行替换会把整段 JSON 塞进 <title>：标题里只能是字面量占位符，不能出现载荷
    assert "__DATA_JSON__" in m.group(1) and "__TITLE__" in m.group(1)
    assert '"report"' not in m.group(1) and "meta" not in m.group(1)
    payload = json.loads(PAYLOAD_RE.search(doc).group(1))
    assert payload["report"] == data
    assert doc.count("<title>") == 1 and doc.count('id="report-data"') == 1
    assert "<script>alert(1)</script>" not in doc


def test_sf2_payload_placeholders_are_not_treated_as_template_tokens():
    data = {"meta": {"warnings": ["__TITLE__", "__DATA_JSON__"], "note": "__TITLE__ __DATA_JSON__"},
            "paired": [{"arm": "ptc", "non_inferior": "__DATA_JSON__"}]}
    doc = html_report.render_html(data, {"adjust_label": "__TITLE__"}, title="正常标题")
    assert "<title>正常标题</title>" in doc
    payload = json.loads(PAYLOAD_RE.search(doc).group(1))
    assert payload["report"]["meta"]["warnings"] == ["__TITLE__", "__DATA_JSON__"]
    assert payload["report"]["paired"][0]["non_inferior"] == "__DATA_JSON__"
    assert payload["scorecard"]["adjust_label"] == "__TITLE__"
    # 数据载荷完整落在 script 标签里，不会反过来替换模板占位符
    assert 'id="report-data" type="application/json">{' in doc


def test_sf2_template_has_single_placeholder_each_and_script_json_remains_safe():
    assert html_report.HTML_TEMPLATE.count("__TITLE__") == 1
    assert html_report.HTML_TEMPLATE.count("__DATA_JSON__") == 1
    doc = html_report.render_html({"meta": {"warnings": ["</script><img src=x onerror=1>"]}}, None, title="<b>x</b>")
    assert "<title>&lt;b&gt;x&lt;/b&gt;</title>" in doc
    assert "<img" not in doc
    payload = json.loads(PAYLOAD_RE.search(doc).group(1))
    assert payload["report"]["meta"]["warnings"] == ["</script><img src=x onerror=1>"]


# ---------------------------------------------------------------- S-F4 缺 dimension 的旧账本

def test_sf4_legacy_ledger_without_dimension_reports_unclassified(tmp_path):
    recs = []
    for arm in ("std", "ptc"):
        for i in range(3):
            recs.append({"arm": arm, "task_id": f"know-mmlupro-{i}", "rep": 0, "rid": f"{arm}{i}",
                         "pass": (i > 0) if arm == "ptc" else True, "ts": 1})
    _write_jsonl(tmp_path / "results_all.jsonl", recs)
    data, md = _analyze(tmp_path)
    assert data["paired"] and data["paired"][0]["non_inferior"] == "设计不一致，不下结论"
    assert [d["dimension"] for d in data["dimensions"]] == ["未分类"]
    arms = data["dimensions"][0]["arms"]
    assert arms["std"]["n"] == 3 and arms["ptc"]["n"] == 3
    assert arms["std"]["acc_pct"] == 100.0 and arms["ptc"]["acc_pct"] == pytest.approx(66.67, abs=0.01)
    assert any("缺少 dimension" in w and "记录不完整，仅描述" in w for w in data["meta"]["warnings"])
    assert "未分类" in md and "记录不完整，仅描述" in md and "Traceback" not in md


def test_sf4_mixed_missing_or_empty_dimension_only_affects_those_records(tmp_path):
    recs = []
    for arm in ("std", "ptc"):
        for i in range(3):
            rec = _row(arm, f"know-mmlupro-{i}", ok=(i != 0))
            if i == 0:
                rec.pop("dimension")
            elif i == 1:
                rec["dimension"] = ""
            else:
                rec["dimension"] = "知识"
            recs.append(rec)
    _write_jsonl(tmp_path / "results_all.jsonl", recs)
    data, md = _analyze(tmp_path)
    dims = {d["dimension"]: {arm: v["n"] for arm, v in d["arms"].items()} for d in data["dimensions"]}
    assert dims == {"未分类": {"std": 2, "ptc": 2}, "知识": {"std": 1, "ptc": 1}}
    note = [w for w in data["meta"]["warnings"] if "缺少 dimension" in w]
    assert len(note) == 1 and "4 条" in note[0]
    assert "未分类" in md and "知识" in md


def test_sf4_missing_dimension_without_base_still_outputs_report(tmp_path):
    _write_jsonl(tmp_path / "results_all.jsonl",
                 [{"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "p1", "pass": True, "ts": 1}])
    data, md = _analyze(tmp_path)
    assert data["overview"] and not data["paired"]
    assert any("没有可计分记录" in w for w in data["meta"]["warnings"])
    assert "Traceback" not in md


# ---------------------------------------------------------------- S-F5 评分卡综合分口径

def test_sf5_docstring_matches_equal_weight_over_present_dimensions():
    doc = scorecard.__doc__ or ""
    assert "本次有题的内置维度" in doc and "不按题数加权" in doc
    assert "plugin-stress" in doc and "各 50%" in doc
    assert "综合分 = 4 个内置维度分的等权平均" not in doc
    assert "4 个内置维度分的等权平均（各 25%" not in doc
    cdoc = scorecard.compute.__doc__ or ""
    assert "本次有题的内置维度" in cdoc and "不按题数加权" in cdoc


def test_sf5_overall_weights_only_present_builtin_dimensions():
    # 只覆盖 编程（算法编程轴）与 日常办公（文件办公轴）两维，类似 plugin-stress：
    # 实现口径是两维各 50%，不是四个内置维度各 25%。
    scores = {
        "std": {"code-lcb-1": 1.0, "code-lcb-2": 1.0, "office-self-1": 0.0, "office-self-2": 0.0},
        "ptc": {"code-lcb-1": 0.5, "code-lcb-2": 0.5, "office-self-1": 1.0, "office-self-2": 1.0},
    }
    res = scorecard.compute(scores, {}, "std", n_boot=50)
    assert res["axes"]["std"] == {"算法编程": 100.0, "文件办公": 0.0}
    assert res["dims"]["std"] == {"编程": 100.0, "日常办公": 0.0}
    assert res["overall"]["std"] == pytest.approx(50.0)
    assert res["overall"]["ptc"] == pytest.approx(75.0)
    assert res["overall_basis"] == "builtin_dims"
    assert len(res["dims"]["std"]) == 2
    assert "2 维度等权" in scorecard.table_md(res, "std")


def test_sf5_full_four_dimensions_are_each_a_quarter():
    scores = {"std": {"code-lcb-0": 1.0, "office-self-0": 0.0, "know-0": 1.0, "long-chain-0": 0.0},
              "ptc": {"code-lcb-0": 0.5, "office-self-0": 0.5, "know-0": 0.5, "long-chain-0": 0.5}}
    res = scorecard.compute(scores, {}, "std", n_boot=20)
    assert set(res["dims"]["std"]) == {"编程", "日常办公", "知识", "长任务注意力"}
    assert res["overall"]["std"] == pytest.approx(50.0)
    assert res["overall"]["ptc"] == pytest.approx(50.0)
    # 四维齐全时每维 25%：整体分就是四个维度分的等权平均
    assert res["overall"]["std"] == pytest.approx(sum(res["dims"]["std"].values()) / 4)


# ---------------------------------------------------------------- S-F3 非劣效门槛与演练断言

def _paired_row(**kw):
    base = {"arm": "ptc", "n_items": 7, "n_clusters": 5, "non_inferior": "样本不足，不下结论", "design_issues": []}
    base.update(kw)
    return base


def test_sf3_gate_helper_flags_yes_below_either_threshold():
    meta = {"min_items": 30, "min_clusters": 10}

    def probs(**kw):
        return rehearse.gate_verdict_errors({"meta": meta, "paired": [_paired_row(**kw)]})

    # 7 题/5 簇却判「是」：删掉最小样本门禁的变异必须被演练断言抓到
    assert probs(non_inferior="是") != []
    assert probs(n_items=30, n_clusters=9, non_inferior="是") != []    # 题数够、簇不够
    assert probs(n_items=29, n_clusters=20, non_inferior="是") != []   # 簇够、题数不够
    assert probs(n_items=30, n_clusters=10, non_inferior="是") == []
    assert probs() == []                                               # 低于门槛且正确标注样本不足
    assert probs(n_items=30, n_clusters=10, non_inferior="未能证明") == []
    assert probs(non_inferior="未能证明") != []                         # 未放宽门槛时低于门槛不能只写未能证明
    assert probs(non_inferior="设计不一致，不下结论", design_issues=["x"]) == []
    assert rehearse.gate_verdict_errors(
        {"meta": dict(meta, interim=True), "paired": [_paired_row(non_inferior="期中诊断，不下结论")]}) == []
    assert rehearse.gate_verdict_errors({"meta": meta, "paired": []}) != []


def test_sf3_rehearsal_task_pool_supports_full_size_and_small_mode():
    assert rehearse.DEFAULT_TASKS >= 30 and rehearse.SMALL_TASKS <= 14
    full = rehearse.pick_tasks(str(ROOT), rehearse.DEFAULT_TASKS)
    assert len(full) == len(set(full)) == rehearse.DEFAULT_TASKS
    assert all((ROOT / "tasks" / tid / "task.json").is_file() for tid in full)
    kinds = {rehearse._grader_kind(json.loads((ROOT / "tasks" / tid / "task.json").read_text(encoding="utf-8"))["grader"])
             for tid in full}
    assert kinds >= {"mcq", "exact_int", "self_chain", "self_o", "ssb_cells"}
    small = rehearse.pick_tasks(str(ROOT), 10)
    assert len(small) == 10 and small == rehearse.pick_tasks(str(ROOT), 10)


def _planned_pairs(tmp_path, count, cluster):
    recs = []
    for i in range(count):
        tid = f"know-mmlupro-{90000 + i}"
        for arm in ("std", "ptc"):
            recs.append(_row(arm, tid, 0, ok=True, cluster=cluster(i)))
    tids = sorted({r["task_id"] for r in recs})
    cfg = {"arms": {"std": {}, "ptc": {}}, "model": "m", "final_stage": "stage1",
           "stages": {"stage1": {"rep_from": 0, "rep_to": 1}}}
    suite, config = tmp_path / "suite.json", tmp_path / "config.json"
    suite.write_text(json.dumps({"task_ids": tids}), encoding="utf-8")
    config.write_text(json.dumps(cfg), encoding="utf-8")
    stamp = analyze.provenance.plan_stamp(cfg, tids)
    exp = {"id": "one", "environment_id": "env", "dsh_version": "1", "model": "m"}
    _write_jsonl(tmp_path / "results_all.jsonl",
                 [dict(r, experiment=exp, plan=stamp, grading_id="g", host="linux", unverified=False, resampled=0)
                  for r in recs])
    _write_jsonl(tmp_path / "usage_all.jsonl",
                 [dict(status=200, tag=r["rid"], input_tokens=1, output_tokens=1, resp_model="m") for r in recs])
    return ("--suite", suite, "--config", config)


@pytest.mark.parametrize("count, n_clusters, expected", [
    (30, 10, "是"),                  # 恰好达到门槛：题级与簇级双下限都过才判「是」
    (30, 9, "样本不足，不下结论"),     # 簇级不足：题数够也不给「是」
    (29, 10, "样本不足，不下结论"),    # 题数不足：簇数够也不给「是」
])
def test_sf3_gate_requires_both_item_and_cluster_minimums(tmp_path, count, n_clusters, expected):
    args = _planned_pairs(tmp_path, count, lambda i: f"c{i % n_clusters}")
    data, md = _analyze(tmp_path, *args)
    row = data["paired"][0]
    assert (data["meta"]["min_items"], data["meta"]["min_clusters"]) == (30, 10)
    assert (row["n_items"], row["n_clusters"]) == (count, n_clusters)
    assert row["non_inferior"] == expected
    assert not row["design_issues"]
    assert rehearse.gate_verdict_errors(data) == []
    if expected == "是":
        assert "样本量不足" not in md
    else:
        assert "样本量不足" in md


def test_sf3_small_report_flagged_if_sample_gate_mutation_returns_yes(tmp_path):
    args = _planned_pairs(tmp_path, 6, lambda i: f"c{i}")
    data, _ = _analyze(tmp_path, *args)
    assert data["paired"][0]["non_inferior"] == "样本不足，不下结论"
    assert rehearse.gate_verdict_errors(data) == []
    # 模拟「删掉最小样本门禁」后的报告：小样本被判「是」；演练的硬断言必须抓到
    mutated = json.loads(json.dumps(data))
    mutated["paired"][0]["non_inferior"] = "是"
    problems = rehearse.gate_verdict_errors(mutated)
    assert problems and "却被判" in problems[0]


# ---------------------------------------------------------------- S-F1 统计消费侧：事件读取错误/不可信标记传播

def test_sf1_analyze_and_snapshot_propagate_event_read_errors_and_untrusted_flags(tmp_path):
    bad_events = {"tool_calls_ev": 2, "tool_dur_ms_total": 200.0, "tool_errors": 0, "pruned_count": 1,
                  "pruned_chars": 100, "pruned_tokens": 0, "reread_after_prune": 0, "compaction_events": 0,
                  "compaction_dur_s": 0.0, "llm_retries": 0,
                  "event_read_errors": {"events.jsonl": "truncated_zstd", "session/main.jsonl": "bad_jsonl_line"},
                  "session_partial": True, "untrusted_fields": ["tool_stats", "tool_calls_ev"],
                  "tool_stats": {"read": {"calls": 2, "dur_ms": 200.0, "errors": 0, "pruned": 1}}}
    good_events = dict(bad_events, event_read_errors={}, session_partial=False, untrusted_fields=[])
    recs = []
    for i in range(3):
        recs.append(_row("std", f"know-mmlupro-{9100 + i}", events=dict(bad_events)))
        recs.append(_row("ptc", f"know-mmlupro-{9100 + i}", events=dict(good_events)))
    _write_jsonl(tmp_path / "results_all.jsonl", recs)
    data, md = _analyze(tmp_path)
    dg = data["diagnostics"]["std"]
    assert dg["event_read_errors"] == {"truncated_zstd": 3, "bad_jsonl_line": 3}
    assert dg["session_partial_runs"] == 3
    assert dg["untrusted_fields"] == {"tool_stats": 3, "tool_calls_ev": 3}
    assert data["diagnostics"]["ptc"]["event_read_errors"] == {}
    assert data["diagnostics"]["ptc"]["session_partial_runs"] == 0 and data["diagnostics"]["ptc"]["untrusted_fields"] == {}
    warnings = data["meta"]["warnings"]
    assert any("事件日志无法读取" in w and "truncated_zstd" in w for w in warnings)
    assert any("会话事件日志读取不完整" in w for w in warnings)
    assert any("agent 可写会话目录" in w and "tool_stats" in w for w in warnings)
    assert "truncated_zstd" in md and "agent 可写会话目录" in md

    snap = tmp_path / "std_snap.json"
    p = subprocess.run([sys.executable, str(BENCH / "snapshot.py"), "--runs", str(tmp_path), "--arm", "std",
                        "--out", str(snap), "--config", str(tmp_path / "no-config.json")],
                       capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, (p.stdout[-2000:], p.stderr[-2000:])
    snap_doc = json.loads(snap.read_text(encoding="utf-8"))
    saved = snap_doc["records"][0]["events"]
    assert saved["event_read_errors"]["events.jsonl"] == "truncated_zstd"
    assert saved["session_partial"] is True and saved["untrusted_fields"] == ["tool_stats", "tool_calls_ev"]
    # 只有候选臂的 live 目录 + 冻结基线：基线的读取错误/不可信标记仍要传播到报告与告警
    live = tmp_path / "live"
    live.mkdir()
    _write_jsonl(live / "results_ptc.jsonl", [r for r in recs if r["arm"] == "ptc"])
    _write_jsonl(live / "usage_ptc_r0.jsonl",
                 [dict(status=200, tag=r["rid"], input_tokens=1, output_tokens=1, resp_model="m")
                  for r in recs if r["arm"] == "ptc"])
    bdata, bmd = _analyze(live, "--baseline", snap)
    bdg = bdata["diagnostics"]["std"]
    assert bdg["event_read_errors"] == {"truncated_zstd": 3, "bad_jsonl_line": 3}
    assert bdg["session_partial_runs"] == 3 and bdg["untrusted_fields"] == {"tool_stats": 3, "tool_calls_ev": 3}
    bwarn = bdata["meta"]["warnings"]
    assert any("事件日志无法读取" in w and "truncated_zstd" in w for w in bwarn)
    assert any("agent 可写会话目录" in w for w in bwarn)
    assert "truncated_zstd" in bmd
def test_sf1_truncated_session_zstd_keeps_host_events_and_surfaces_warning(tmp_path):
    zstd = pytest.importorskip("zstandard")
    z = zstd.ZstdCompressor()
    rows = []
    for arm in ("std", "ptc"):
        for i in range(3):
            tid = f"know-mmlupro-{9200 + i}"
            rid = f"{arm}-{tid}-0"
            rows.append(_row(arm, tid, rid=rid, tag=rid, dimension="知识"))
            ld = tmp_path / "_logs" / rid
            (ld / "session").mkdir(parents=True)
            evs = []
            for k in range(5):
                evs.append({"type": "tool/call", "callId": str(k), "toolName": "read",
                            "args": {"path": f"f{k}.py"}, "durationMs": 100})
                evs.append({"type": "tool/result", "callId": str(k), "toolName": "read", "content": "ok"})
            (ld / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in evs), encoding="utf-8")
            # 两帧会话：第一帧完整（2 个调用），第二帧被截断；旧实现会让 session 的 2 个调用覆盖完整 events 的 5 个
            frame1 = z.compress("".join(json.dumps(e) + "\n" for e in evs[:4]).encode("utf-8"))
            frame2 = z.compress("".join(json.dumps(e) + "\n" for e in evs[4:8]).encode("utf-8"))
            (ld / "session" / "main.jsonl.zstd").write_bytes(frame1 + frame2[:-5])
    _write_jsonl(tmp_path / "results_all.jsonl", rows)
    data, md = _analyze(tmp_path)
    for arm in ("std", "ptc"):
        dg = data["diagnostics"][arm]
        assert dg["event_read_errors"] == {"truncated_zstd": 3}
        assert dg["session_partial_runs"] == 3
        # 宿主捕获的完整 events.jsonl（每次 5 个调用 ×100ms）不被截断的 session 覆盖
        assert dg["ev_tool_calls"] == 15 and dg["ev_tool_dur_s"] == pytest.approx(1.5)
    warnings = data["meta"]["warnings"]
    assert any("事件日志无法读取" in w and "truncated_zstd 3 份" in w for w in warnings)
    assert any("会话事件日志读取不完整" in w for w in warnings)
    assert "truncated_zstd" in md
def test_sf3_verdict_mismatches_asserts_actual_non_inferior_values():
    # 小样本：正确值是「样本不足，不下结论」；若实现给出「是」（删门槛变异），断言必须报不一致
    small = {"meta": {"min_items": 30, "min_clusters": 10},
             "paired": [_paired_row(arm="ptc"), _paired_row(arm="empty")]}
    gate_met, bad = rehearse.verdict_mismatches(small)
    assert gate_met is False and bad == []
    mutated = json.loads(json.dumps(small))
    mutated["paired"][0]["non_inferior"] = "是"
    gate_met, bad = rehearse.verdict_mismatches(mutated)
    assert gate_met is False and any(x.startswith("ptc:") for x in bad)
    # 达到门槛：同解臂必须「是」、空答卷负对照必须「未能证明」；不能只检查报告里出现「非劣效」字样
    big = {"meta": {"min_items": 30, "min_clusters": 10},
           "paired": [_paired_row(arm="ptc", n_items=36, n_clusters=32, non_inferior="是"),
                      _paired_row(arm="empty", n_items=36, n_clusters=32, non_inferior="未能证明")]}
    gate_met, bad = rehearse.verdict_mismatches(big)
    assert gate_met is True and bad == []
    for arm, wrong in (("ptc", "未能证明"), ("empty", "是"), ("ptc", "样本不足，不下结论")):
        bad_doc = json.loads(json.dumps(big))
        for row in bad_doc["paired"]:
            if row["arm"] == arm:
                row["non_inferior"] = wrong
        gate_met, bad = rehearse.verdict_mismatches(bad_doc)
        assert gate_met is True and any(x.startswith(arm + ":") for x in bad)
