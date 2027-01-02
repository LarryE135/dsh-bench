"""审计「统计、报告与发布」部分（S-02 ~ S-23）与下游 #7/#11/#12/#14/#15/#16/#17 的回归测试。

每个用例都对应一条修复：把修复撤掉，对应用例就会失败。
"""
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
TOOLS = ROOT / "tools"
for p in (str(BENCH), str(TOOLS)):
    if p not in sys.path:
        sys.path.insert(0, p)
import analyze  # noqa: E402
import check_package  # noqa: E402
import events  # noqa: E402
import html_report  # noqa: E402
import scorecard  # noqa: E402
import snapshot  # noqa: E402

MY_FILES = ["bench/analyze.py", "bench/events.py", "bench/html_report.py", "bench/scorecard.py", "bench/snapshot.py",
            "bench/sample_size.py", "bench/suites.py", "tools/pack_package.py", "tools/check_package.py",
            ".github/workflows/ci.yml", ".github/workflows/release.yml"]


# ---------------------------------------------------------------- helpers

def rows(path, records):
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records), encoding="utf-8")


def row(arm, tid, rep=0, ok=True, ts=1.0, **extra):
    rid = f"{arm}-{tid}-{rep}"
    base = {"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True, "ts": ts, "pass": ok,
            "status": "ok", "wall_s": 1.0, "dimension": "audit", "detail": {}, "task_sha": "v1", "model": "m"}
    base.update(extra)
    return base


def cli(script, *args, expected=0, cwd=None):
    p = subprocess.run([sys.executable, str(script), *map(str, args)], capture_output=True, encoding="utf-8",
                       errors="replace", cwd=cwd)
    assert p.returncode == expected, (p.stdout[-3000:], p.stderr[-3000:])
    return p


def report(tmp, *extra, config=None):
    out = tmp / "report.json"
    md = tmp / "report.md"
    cli(BENCH / "analyze.py", "--runs", tmp, "--json-out", out, "--out", md,
        "--config", config or (tmp / "no-config.json"), *extra)
    return json.loads(out.read_text(encoding="utf-8")), md.read_text(encoding="utf-8")


def paired_runs(tmp, n_tasks, reps=1, cluster=None, flip=()):
    recs = []
    for i in range(n_tasks):
        tid = f"know-mmlupro-{90000 + i}"
        for rep in range(reps):
            extra = {"cluster": cluster(i)} if cluster else {}
            recs.append(row("std", tid, rep, ok=True, **extra))
            recs.append(row("ptc", tid, rep, ok=(i not in flip), **extra))
    rows(tmp / "results_all.jsonl", recs)
    return recs


# ---------------------------------------------------------------- S-02 快照保存 events

def _event_rows(tmp):
    ev = {"tool_calls_ev": 7, "tool_dur_ms_total": 700.0, "tool_errors": 0, "pruned_count": 2, "pruned_chars": 900,
          "pruned_tokens": 0, "reread_after_prune": 1, "compaction_events": 0, "compaction_dur_s": 0.0,
          "llm_retries": 0, "event_read_errors": {}, "tool_stats": {"read": {"calls": 7, "dur_ms": 700.0,
                                                                              "errors": 0, "pruned": 2}}}
    recs = [row(a, f"know-mmlupro-{9000 + i}", events=ev) for a in ("std", "ptc") for i in range(3)]
    rows(tmp / "results_all.jsonl", recs)


def test_s02_snapshot_keeps_events_and_baseline_diagnostics_not_zero(tmp_path):
    _event_rows(tmp_path)
    snap_path = tmp_path / "snap.json"
    cli(BENCH / "snapshot.py", "--runs", tmp_path, "--arm", "std", "--out", snap_path, "--config", tmp_path / "x.json")
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    assert snap["events_saved"] is True
    assert all(r["events"]["tool_calls_ev"] == 7 for r in snap["records"])
    live = tmp_path / "live"
    live.mkdir()
    rows(live / "results_ptc.jsonl", [json.loads(l) for l in (tmp_path / "results_all.jsonl").read_text().splitlines()
                                      if json.loads(l)["arm"] == "ptc"])
    data, _ = report(live, "--baseline", snap_path)
    assert data["diagnostics"]["std"]["ev_tool_calls"] == 21
    assert not data["diagnostics"]["std"].get("events_unavailable")


def test_s02_old_snapshot_without_events_is_marked_not_zero(tmp_path):
    _event_rows(tmp_path)
    snap_path = tmp_path / "snap.json"
    cli(BENCH / "snapshot.py", "--runs", tmp_path, "--arm", "std", "--out", snap_path, "--config", tmp_path / "x.json")
    snap = json.loads(snap_path.read_text(encoding="utf-8"))
    snap.pop("events_saved")
    for r in snap["records"]:
        r.pop("events")
    snap_path.write_text(json.dumps(snap, ensure_ascii=False), encoding="utf-8")
    live = tmp_path / "live"
    live.mkdir()
    rows(live / "results_ptc.jsonl", [row("ptc", f"know-mmlupro-{9000 + i}") for i in range(3)])
    data, md = report(live, "--baseline", snap_path)
    dg = data["diagnostics"]["std"]
    assert dg["events_unavailable"] is True and dg["ev_tool_calls"] is None
    assert "快照未保存" in " ".join(data["meta"]["baseline_notes"])
    page = html_report.render_html(data)
    assert "快照未保存" in page


# ---------------------------------------------------------------- S-03 裁切后返工只算读取

def _pruned_read(path):
    return [{"type": "tool/call", "callId": "1", "toolName": "read", "args": {"path": path}},
            {"type": "tool/result", "callId": "1", "toolName": "read",
             "content": "[... 19191 chars pruned; full output: spill/pruned/x1.txt]"}]


def test_s03_running_or_testing_the_file_is_not_rework():
    ev = _pruned_read("src/solution.py") + [
        {"type": "tool/call", "callId": "2", "toolName": "bash",
         "args": {"command": "python -m pytest tests/test_solution.py && python solution.py"}}]
    s = events.analyze_events(ev)
    assert s["pruned_count"] == 1 and s["reread_after_prune"] == 0


def test_s03_same_basename_in_other_dir_is_not_rework():
    ev = _pruned_read("a/config.json") + [
        {"type": "tool/call", "callId": "2", "toolName": "read", "args": {"path": "b/config.json"}}]
    assert events.analyze_events(ev)["reread_after_prune"] == 0


def test_s03_real_rereads_still_count():
    cat = _pruned_read("a/config.json") + [
        {"type": "tool/call", "callId": "2", "toolName": "bash", "args": {"command": "cat a/config.json | head -50"}}]
    spill = _pruned_read("src/solution.py") + [
        {"type": "tool/call", "callId": "2", "toolName": "read", "args": {"path": "/tmp/w/spill/pruned/x1.txt"}}]
    abs_path = _pruned_read("src/solution.py") + [
        {"type": "tool/call", "callId": "2", "toolName": "read", "args": {"path": "/tmp/w/abc/work/src/solution.py"}}]
    code = _pruned_read("data.csv") + [
        {"type": "tool/call", "callId": "2", "toolName": "run_code", "args": {"code": "print(open('data.csv').read())"}}]
    for ev in (cat, spill, abs_path, code):
        assert events.analyze_events(ev)["reread_after_prune"] == 1, ev[-1]


# ---------------------------------------------------------------- S-04 唯一主终点

def test_s04_report_names_delta_accuracy_as_single_primary_endpoint(tmp_path):
    paired_runs(tmp_path, 4)
    data, md = report(tmp_path)
    assert "唯一的主终点是**配对 Δ正确率**" in md
    assert "以「综合分」为主" not in md
    assert data["meta"]["primary_endpoint"] == "paired_delta_accuracy"
    assert "主终点" in scorecard.READING_NOTE and "描述性" in scorecard.READING_NOTE


# ---------------------------------------------------------------- S-05 / #11 多重比较

def test_s05_holm_and_bonferroni_adjustment_values():
    p = {"a": 0.01, "b": 0.04, "c": 0.03}
    holm = scorecard.adjust_pvalues(p, "holm")
    assert holm == pytest.approx({"a": 0.03, "c": 0.06, "b": 0.06})
    assert scorecard.adjust_pvalues(p, "bonferroni") == pytest.approx({"a": 0.03, "b": 0.12, "c": 0.09})
    assert scorecard.adjust_pvalues(p, "none") == p


def _scores():
    tids = [f"{pre}{i}" for _, _, pre in scorecard.AXES for i in range(6)]
    std = {t: (1.0 if i % 2 else 0.0) for i, t in enumerate(tids)}
    ptc = {t: (1.0 if i % 3 else 0.0) for i, t in enumerate(tids)}
    return {"std": std, "ptc": ptc}


def test_s05_compute_holm_widens_delta_interval_and_reports_adjusted_p():
    plain = scorecard.compute(_scores(), {}, "std", n_boot=400)
    holm = scorecard.compute(_scores(), {}, "std", n_boot=400, adjust="holm")
    assert plain["adjust"]["method"] == "none" and plain["adjust"]["delta_conf"] == pytest.approx(0.95)
    assert holm["adjust"]["delta_conf"] == pytest.approx(1 - 0.05 / len(scorecard.AXES))
    axis = "算法编程"
    lo0, hi0 = plain["delta"]["ptc"][axis][1]
    lo1, hi1 = holm["delta"]["ptc"][axis][1]
    assert lo1 <= lo0 and hi1 >= hi0
    info = holm["delta_info"]["ptc"][axis]
    assert info["p_adj"] >= info["p"]


def test_s05_scorecard_cli_labels_adjustment(tmp_path):
    recs = [row(a, f"{pre}{i}", ok=bool((i + (a == "ptc")) % 2)) for a in ("std", "ptc")
            for _, _, pre in scorecard.AXES for i in range(4)]
    rows(tmp_path / "results_all.jsonl", recs)
    out = tmp_path / "sc"
    cli(BENCH / "scorecard.py", "--runs", tmp_path, "--out", out, "--config", tmp_path / "x.json")
    assert "未做多重比较校正" in (tmp_path / "sc.md").read_text(encoding="utf-8")
    cli(BENCH / "scorecard.py", "--runs", tmp_path, "--out", out, "--config", tmp_path / "x.json", "--adjust", "holm")
    sc = json.loads((tmp_path / "sc.json").read_text(encoding="utf-8"))
    assert sc["adjust"] == "holm" and "Holm" in (tmp_path / "sc.md").read_text(encoding="utf-8")
    page = html_report.render_html({"meta": {}}, sc)
    payload = json.loads(re.search(r'id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1))
    assert payload["scorecard"]["axes"] and "Holm" in payload["scorecard"]["adjust_label"]


# ---------------------------------------------------------------- S-06 CI 无参考解上限

def _gate_script(job):
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))
    step = next(s for s in wf["jobs"][job]["steps"] if "selftest.py" in str(s.get("run", "")))
    return wf, step["run"]


@pytest.mark.skipif(os.name == "nt" or shutil.which("bash") is None, reason="CI 的这段门禁跑在 Linux bash 上")
@pytest.mark.parametrize("job,env_key", [("selftest", "SELFTEST_MAX_NO_ORACLE_SKIP_JS"), ("selftest-js", "SELFTEST_MAX_NO_ORACLE")])
def test_s06_ci_caps_no_oracle_count(tmp_path, job, env_key):
    wf, script = _gate_script(job)
    cap = int(wf["env"][env_key])
    assert cap == 0  # 全部编程题都有参考解（abc398_g / arc191_d 已补）
    fake = tmp_path / "fake_selftest.py"
    fake.write_text("import sys\nprint('empty=1, positive=1, no oracle=%s {}' % sys.argv[1])\n", encoding="utf-8")
    for n, want in ((cap, 0), (cap + 1, 1)):
        run = script.replace("python bench/selftest.py tasks", f"{sys.executable} {fake} {n}").replace("python -", f"{sys.executable} -")
        p = subprocess.run(["bash", "-eo", "pipefail", "-c", run], cwd=tmp_path, capture_output=True, text=True,
                           env={**os.environ, env_key: str(cap)})
        assert (p.returncode != 0) == bool(want), (n, p.stdout, p.stderr)


# ---------------------------------------------------------------- S-07 / #7 发版门禁

def test_s07_release_requires_green_ci_and_version_gate():
    wf = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text(encoding="utf-8"))
    assert wf["permissions"].get("actions") == "read"
    runs = "\n".join(str(s.get("run", "")) for s in wf["jobs"]["build-and-publish"]["steps"])
    assert "--require-ci-green" in runs and "--versions-only --release" in runs
    assert "rehearse.py" in runs and "py_compile bench/*.py" not in runs
    names = [s.get("name", "") for s in wf["jobs"]["build-and-publish"]["steps"]]
    assert names.index("该提交的 CI 必须已全绿（门禁不弱于 ci.yml）") < names.index("发布到 GitHub Releases")


def test_s07_ci_verdict():
    exp = check_package.ci_expected_jobs(str(ROOT))
    # MT-F1：新增 mem-bench 十模块矩阵与双平台严格合并两个 job，发版门禁必须一并覆盖
    assert len(exp) == 8 and "Docker 隔离镜像构建校验" in exp
    assert "mem-bench 十模块回归" in exp and "mem-bench 双平台严格合并" in exp
    sha = "a" * 40
    jobs_ok = [{"name": n + (" (3.9)" if i == 0 else ""), "conclusion": "success"} for i, n in enumerate(exp)]
    run = {"id": 1, "head_sha": sha, "status": "completed", "conclusion": "success", "run_number": 3}
    assert check_package.ci_verdict(exp, [run], {1: jobs_ok}, sha)[0]
    assert not check_package.ci_verdict(exp, [], {}, sha)[0]
    assert not check_package.ci_verdict(exp, [dict(run, conclusion="failure")], {1: jobs_ok}, sha)[0]
    assert not check_package.ci_verdict(exp, [run], {1: jobs_ok[:-1]}, sha)[0]
    no_merge = [j for j in jobs_ok if j["name"] != "mem-bench 双平台严格合并"]
    assert not check_package.ci_verdict(exp, [run], {1: no_merge}, sha)[0]
    skipped = [dict(j, conclusion="skipped") if j["name"].startswith("Docker") else j for j in jobs_ok]
    assert not check_package.ci_verdict(exp, [run], {1: skipped}, sha)[0]
    assert not check_package.ci_verdict(exp, [dict(run, head_sha="b" * 40)], {1: jobs_ok}, sha)[0]


def test_s07_memory_ci_requires_both_platforms_and_full_coverage():
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    check, merge = jobs["mem-bench"], jobs["mem-bench-merge"]
    assert check["runs-on"] == "${{ matrix.os }}"
    assert {label.split("-")[0] for label in check["strategy"]["matrix"]["os"]} >= {"ubuntu", "windows"}
    assert merge["needs"] == "mem-bench"
    assert not any(job.get("continue-on-error") for job in (check, merge))
    commands = "\n".join(step.get("run", "") for step in merge["steps"])
    assert "check-modules --merge" in commands and "--require-all" in commands
    for platform in ("ubuntu", "windows"):
        assert f"downloads/{platform}/modules.json" in commands


def _pkg_copy(tmp_path):
    dst = tmp_path / "pkg"
    dst.mkdir()
    for name in ("VERSION", "README.md", "CHANGELOG.md", "THIRD-PARTY-DATA.md"):
        shutil.copy(ROOT / name, dst / name)
    shutil.copytree(ROOT / "manifest", dst / "manifest")
    return dst


def test_s17_readme_version_must_match_version_file(tmp_path):
    assert check_package.check_versions(str(ROOT)) == []
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert f"版本：`{ver}`" in readme
    pkg = _pkg_copy(tmp_path)
    (pkg / "README.md").write_text(readme.replace(f"版本：`{ver}`", "版本：`1.3.0`"), encoding="utf-8")
    assert any("README.md 写的版本是 1.3.0" in b for b in check_package.check_versions(str(pkg)))
    (pkg / "README.md").write_text(readme.replace(f"dsh-bench-v{ver}.zip", "dsh-bench-v1.3.0.zip"), encoding="utf-8")
    assert any("dsh-bench-v1.3.0" in b for b in check_package.check_versions(str(pkg)))
    (pkg / "README.md").write_text(readme, encoding="utf-8")
    (pkg / "CHANGELOG.md").write_text("# x\n\n## Unreleased\n\n## 1.2.9\n", encoding="utf-8")
    bad = check_package.check_versions(str(pkg), release=True)
    assert any("Unreleased" in b for b in bad) and any("1.2.9" in b for b in bad)


# ---------------------------------------------------------------- S-08 最小样本门槛

def planned_pairs(tmp, count, cluster):
    recs = paired_runs(tmp, count, cluster=cluster)
    tids = sorted({r["task_id"] for r in recs})
    cfg = {"arms": {"std": {}, "ptc": {}}, "model": "m", "final_stage": "stage1",
           "stages": {"stage1": {"rep_from": 0, "rep_to": 1}}}
    suite, config = tmp / "suite.json", tmp / "config.json"
    suite.write_text(json.dumps({"task_ids": tids}))
    config.write_text(json.dumps(cfg))
    stamp = analyze.provenance.plan_stamp(cfg, tids)
    exp = {"id": "one", "environment_id": "env", "dsh_version": "1", "model": "m"}
    rows(tmp / "results_all.jsonl", [dict(r, experiment=exp, plan=stamp, grading_id="g", host="linux",
                                           unverified=False, resampled=0) for r in recs])
    rows(tmp / "usage_all.jsonl", [dict(status=200, tag=r["rid"], input_tokens=1, output_tokens=1,
                                         resp_model="m") for r in recs])
    return ("--suite", suite, "--config", config)


def test_s08_small_sample_gives_no_noninferiority_verdict(tmp_path):
    args = planned_pairs(tmp_path, 6, cluster=lambda i: f"c{i}")
    data, md = report(tmp_path, *args)
    assert data["paired"][0]["non_inferior"] == "样本不足，不下结论"
    assert "样本量不足" in md
    data, _ = report(tmp_path, *args, "--min-items", "2", "--min-clusters", "2")
    assert "不下结论" in data["paired"][0]["non_inferior"]
    assert "放宽" in " ".join(data["paired"][0]["design_issues"])


def test_s08_enough_items_and_clusters_still_judged(tmp_path):
    args = planned_pairs(tmp_path, 40, cluster=lambda i: f"c{i % 12}")
    data, _ = report(tmp_path, *args)
    assert data["paired"][0]["non_inferior"] == "是"
    assert data["meta"]["min_items"] == 30 and data["meta"]["min_clusters"] == 10


# ---------------------------------------------------------------- S-09 McNemar 按题聚合

def test_s09_sign_test_aggregates_repeats_by_item(tmp_path):
    paired_runs(tmp_path, 3, reps=5, flip={0})
    p = report(tmp_path)[0]["paired"][0]
    assert (p["mcnemar_b"], p["mcnemar_c"]) == (0, 1)
    assert p["mcnemar_unit"] == "cluster" and p["mcnemar_p"] == 1.0
    assert analyze.sign_test_by_item([(1.0, 0.0)] * 6 + [(0.4, 0.4)]) == (6, 0, analyze.mcnemar_exact(6, 0))


# ---------------------------------------------------------------- S-10 机会校正

def test_s10_chance_correction_per_record():
    floor = {f"mcq{i}": 0.25 for i in range(16)}
    recs = [{"task_id": f"mcq{i}", "pass": i < 4} for i in range(16)]
    recs += [{"task_id": f"long-chain-{i}", "pass": True} for i in range(16)]
    assert analyze.chance_corrected_accuracy(recs, floor) == pytest.approx(0.5)


def test_s10_report_uses_per_record_correction(tmp_path):
    lb2 = sorted(t for t in os.listdir(ROOT / "tasks") if t.startswith("long-lb2-"))[:4]
    recs = []
    for a in ("std", "ptc"):
        recs += [row(a, t, ok=(i == 0)) for i, t in enumerate(lb2)]
        recs += [row(a, f"long-chain-x-{i}") for i in range(4)]
    rows(tmp_path / "results_all.jsonl", recs)
    net = report(tmp_path)[0]["net_accuracy"][0]
    assert net["raw_pct"] == pytest.approx(62.5)
    assert net["net_pct"] == pytest.approx(100 * ((1 - .25) / .75 + 3 * (0 - .25) / .75 + 4) / 8)


# ---------------------------------------------------------------- S-11 先取最新再排除

def test_s11_newer_excluded_record_supersedes_older_pass(tmp_path):
    recs = [row("std", "know-mmlupro-1"), row("ptc", "know-mmlupro-1", ts=1.0),
            row("ptc", "know-mmlupro-1", ts=2.0, status="leak_blocked", graded=False, ok=None)]
    rows(tmp_path / "results_all.jsonl", recs)
    data, md = report(tmp_path)
    assert "ptc" not in {o["arm"] for o in data["overview"]}
    analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)
    assert "ptc" not in analyze.VERSIONED and analyze.SUPERSEDED == {"ptc": 1}
    assert any("被同一 (题, 指纹, 第几遍) 的更新记录" in w for w in data["meta"]["warnings"])


def test_s11_newer_valid_record_still_replaces_older_error(tmp_path):
    recs = [row("ptc", "T", ts=1.0, detail={"grader_error": "x"}), row("ptc", "T", ts=2.0, ok=False)]
    rows(tmp_path / "results_all.jsonl", recs)
    analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)
    assert list(analyze.VERSIONED["ptc"].values())[0]["pass"] is False and analyze.EXCLUDED == []


# ---------------------------------------------------------------- S-12 币种与价表

def _cfg(tmp_path, **kw):
    p = tmp_path / "c.json"
    p.write_text(json.dumps(kw), encoding="utf-8")
    return str(p)


def test_s12_currency_and_price_table_must_agree(tmp_path):
    tbl = {"cache_hit": 0.3, "cache_miss": 3.0, "output": 15.0}
    with pytest.raises(SystemExit, match="currency=USD"):
        analyze.load_price(_cfg(tmp_path, currency="USD"))
    with pytest.raises(SystemExit, match="currency=USD"):
        analyze.load_price(_cfg(tmp_path, currency="USD", pricing_cny_per_mtok=tbl))
    with pytest.raises(SystemExit, match="EUR"):
        analyze.load_price(_cfg(tmp_path, currency="EUR", pricing_cny_per_mtok=tbl))
    with pytest.raises(SystemExit, match="fx_usd_cny"):
        analyze.load_price(_cfg(tmp_path, currency="CNY", pricing_usd_per_mtok=tbl))
    with pytest.raises(SystemExit, match="cache_hit"):
        analyze.load_price(_cfg(tmp_path, currency="CNY", pricing_cny_per_mtok={"cache_miss": 1, "output": 2}))
    assert analyze.load_price(_cfg(tmp_path, currency="USD", pricing_usd_per_mtok=tbl, fx_usd_cny=7.2)) == tbl
    assert analyze.CUR == "$" and "未换算" in analyze.PRICE_NOTE
    got = analyze.load_price(_cfg(tmp_path, currency="CNY", pricing_usd_per_mtok=tbl, fx_usd_cny=7.0))
    assert got["output"] == pytest.approx(105.0) and analyze.CUR == "¥" and "fx_usd_cny=7" in analyze.PRICE_NOTE
    for name in ("config.example.json", "configs/anthropic.example.json", "configs/openai-compatible.example.json",
                 "configs/official-deepseek.example.json", "configs/plugin-ab.example.json"):
        analyze.load_price(str(ROOT / name))


# ---------------------------------------------------------------- S-13 多会话文件

def _jsonl(path, items):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(x) + "\n" for x in items), encoding="utf-8")


def test_s13_session_files_parsed_separately(tmp_path):
    prune = {"type": "compaction/prune", "data": {"shadowedSeqs": [3], "shadowedTokens": 500}}
    _jsonl(tmp_path / "session" / "main.jsonl", [prune])
    _jsonl(tmp_path / "session" / "sub" / "agent.jsonl", [prune])
    s = events.summarize_run(str(tmp_path / "events.jsonl"), str(tmp_path / "session"))
    assert s["pruned_count"] == 2 and s["pruned_tokens"] == 1000


def test_s13_prune_only_session_keeps_event_tool_stats(tmp_path):
    calls = []
    for i in range(5):
        calls += [{"type": "tool/call", "callId": str(i), "toolName": "read", "args": {"path": f"f{i}.py"}, "durationMs": 50},
                  {"type": "tool/result", "callId": str(i), "toolName": "read", "content": "ok"}]
    _jsonl(tmp_path / "events.jsonl", calls)
    _jsonl(tmp_path / "session" / "main.jsonl", [{"type": "compaction/prune", "data": {"shadowedSeqs": [1]}}])
    s = events.summarize_run(str(tmp_path / "events.jsonl"), str(tmp_path / "session"))
    assert s["tool_calls_ev"] == 5 and s["tool_dur_ms_total"] == 250.0 and s["pruned_count"] == 1


# ---------------------------------------------------------------- S-14 兜底正则

def test_s14_fallback_marker_ignored_in_tool_output_but_kept_for_compaction():
    ev = [{"type": "tool/call", "callId": "1", "toolName": "bash", "args": {"command": "cat log.txt"}},
          {"type": "tool/result", "callId": "1", "toolName": "bash", "content": "cleaner: pruned 1200 chars from cache"}]
    s = events.analyze_events(ev)
    assert s["pruned_count"] == 0 and s["pruned_chars"] == 0
    comp = [{"type": "compaction/prune", "data": {"shadowedSeqs": [9], "replacement": "已裁切 800 字符"}}]
    s = events.analyze_events(comp)
    assert s["pruned_count"] == 1 and s["pruned_chars"] == 800


# ---------------------------------------------------------------- S-15 NaN

def test_s15_nan_payload_does_not_blank_html(tmp_path):
    page = html_report.render_html({"meta": {"warnings": []}, "overview": [{"arm": "std", "wall_h": float("nan")}]},
                                   {"result": {"axes": {"std": {"知识问答": float("nan")}}, "overall": {"std": float("inf")}}})
    raw = re.search(r'id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1)
    payload = json.loads(raw)
    assert "NaN" not in raw and "Infinity" not in raw
    assert payload["report"]["overview"][0]["wall_h"] is None
    buf = io.StringIO()
    analyze.dump_json({"x": float("nan"), "y": [1.0, float("-inf")]}, buf)
    assert json.loads(buf.getvalue()) == {"x": None, "y": [1.0, None]}


# ---------------------------------------------------------------- S-16 评分卡口径

def test_s16_external_suite_not_merged_into_overall():
    scores = {"std": {"know-1": 0.5, "O01": 0.0}, "ptc": {"know-1": 0.5, "O01": 1.0}}
    res = scorecard.compute(scores, {}, "std", n_boot=20)
    assert res["overall"] == {"std": 50.0, "ptc": 50.0}
    assert res["external"] == {"std": 0.0, "ptc": 100.0}


def test_s16_margin_conf_from_args_and_cluster_ci(tmp_path):
    recs = [row(a, f"long-needle-{d}-{i}", ok=bool((i + (a == "ptc")) % 2)) for a in ("std", "ptc")
            for d in ("a", "b", "c") for i in range(3)]
    rows(tmp_path / "results_all.jsonl", recs)
    cfg = _cfg(tmp_path, margin=3)
    cli(BENCH / "scorecard.py", "--runs", tmp_path, "--out", tmp_path / "sc", "--config", cfg, "--conf", "0.9")
    sc = json.loads((tmp_path / "sc.json").read_text(encoding="utf-8"))
    assert sc["margin"] == 3 and sc["conf"] == 0.9
    assert sc["result"]["adjust"]["margin"] == 3 and sc["result"]["adjust"]["delta_conf"] == pytest.approx(0.9)
    assert sc["result"]["delta_info"]["ptc"]["仓库检索"]["cluster_ci"] is None
    assert "ptc" in sc["design_issues"]  # 旧实验未提供正式计划
    assert "−3 分" in (tmp_path / "sc.md").read_text(encoding="utf-8")


def test_s16_difficulty_weighting_requires_pre_and_filters_it(tmp_path):
    rows(tmp_path / "results_all.jsonl", [row(a, "know-1") for a in ("std", "ptc")])
    p = cli(BENCH / "scorecard.py", "--runs", tmp_path, "--out", tmp_path / "sc", "--config", tmp_path / "x.json",
            "--weighting", "difficulty", expected=2)
    assert "--pre" in p.stderr
    pre = tmp_path / "pre"
    pre.mkdir()
    pilot_rows = [row("std", "know-1", 0, ok=False),
                                        row("std", "know-1", 1, ok=True, status="leak_blocked", graded=False),
                                        row("std", "know-1", 2, ok=True, detail={"grader_error": "x"}),
                                        row("std", "know-2", 0, ok=True, task_sha="old"),
                                        row("std", "know-2", 1, ok=False, task_sha="new", ts=5)]
    rows(pre / "results_std_r0.jsonl", [dict(r, unverified=False, resampled=0) for r in pilot_rows])
    got = analyze.pre_pass_rates([str(pre / "results_std_r0.jsonl")], arm="std")
    assert got == {"know-1": ("v1", [False]), "know-2": ("new", [False])}


def test_s16_docstring_axis_count_matches():
    assert len(scorecard.AXES) == 11 and "11 个能力轴" in scorecard.__doc__ and "8 个能力轴" not in scorecard.__doc__


# ---------------------------------------------------------------- S-18 / #14 题量口径

def test_s18_task_count_wording_consistent(tmp_path):
    c = check_package.task_counts(str(ROOT))
    assert (c["shipped"], c["pool"], c["diagnostic"], c["suite"], c["full"]) == (228, 155, 5, 68, 236)
    assert check_package.check_counts(str(ROOT)) == []
    for rel in ("README.md", "THIRD-PARTY-DATA.md", "docs/design.md", "docs/technical.md"):
        assert "168 道" not in (ROOT / rel).read_text(encoding="utf-8"), rel
    pkg = _pkg_copy(tmp_path)
    readme = (pkg / "README.md").read_text(encoding="utf-8")
    (pkg / "README.md").write_text(readme + "\n「168 道」是完整题单。\n", encoding="utf-8")
    assert any("168 道" in b for b in check_package.check_counts(str(pkg)))


# ---------------------------------------------------------------- S-19 / #17 跨平台命令

def test_s19_docs_and_ci_use_cross_platform_compile_check():
    for rel in ("CONTRIBUTING.md", "README.md", ".github/workflows/ci.yml", ".github/workflows/release.yml"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "py_compile bench/*.py" not in text, rel
    assert "python -m compileall -q bench tools tests" in (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")


# ---------------------------------------------------------------- S-20 / #12 运行条件

def test_s20_run_conditions_in_header(tmp_path):
    recs = [row(a, f"know-mmlupro-{i}", experiment={"id": "E", "reasoning_effort": "high"}, max_parallel=12,
                slots_per_arm=3) for a in ("std", "ptc") for i in range(3)]
    rows(tmp_path / "results_all.jsonl", recs)
    data, md = report(tmp_path)
    cond = data["meta"]["run_conditions"]["ptc"]
    assert cond["reasoning_effort"]["value"] == "high" and cond["max_parallel"]["value"] == "12"
    assert "max_parallel=12" in md and "slots_per_arm=3" in md and "reasoning 档位 high" in md
    page = html_report.render_html(data)
    assert "run_conditions" in page


def test_s20_missing_conditions_are_not_inferred_from_current_config(tmp_path):
    rows(tmp_path / "results_all.jsonl", [row(a, "know-1") for a in ("std", "ptc")])
    cfg = _cfg(tmp_path, max_parallel=6, slot_shards=2, stages={"stage1": {"slots_per_arm": 2}})
    data, md = report(tmp_path, config=cfg)
    cond = data["meta"]["run_conditions"]["std"]
    assert cond["reasoning_effort"]["value"] == "provider 默认档/未记录"
    for key in ("max_parallel", "slots_per_arm", "slot_shards"):
        assert cond[key] == {"value": "未记录", "source": "未记录"}
    assert "provider 默认档/未记录" in md and "max_parallel=未记录" in md
    assert "并发条件未记录" in md and "取自当前 config" not in md


def test_s20_inconsistent_concurrency_warns(tmp_path):
    rows(tmp_path / "results_all.jsonl", [row("std", "know-1", max_parallel=4), row("ptc", "know-1", max_parallel=12)])
    data, _ = report(tmp_path)
    assert any("max_parallel" in w and "不同" in w for w in data["meta"]["warnings"])


# ---------------------------------------------------------------- S-21 / #15 注释版本号

def test_s21_no_internal_version_tags_in_report_code():
    rx = re.compile(r"\bv?1\.[4-9]\.\d\b|\bv1\.[4-9]\b")
    hits = [(f, i + 1, line.strip()) for f in MY_FILES
            for i, line in enumerate((ROOT / f).read_text(encoding="utf-8").splitlines()) if rx.search(line)]
    assert hits == []


# ---------------------------------------------------------------- S-22 / #16 docs 文件名

def test_s22_docs_ascii_names_and_links():
    names = os.listdir(ROOT / "docs")
    assert names and all(n.isascii() for n in names)
    for f in ("design.md", "technical.md", "calibration-workflow.md", "audit-v1.0.0.md", "README.md"):
        assert (ROOT / "docs" / f).is_file()
    old = ("docs/设计.md", "docs/技术.md", "docs/流程-校准.md", "docs/审计-v1.0.0.md")
    for rel in ["README.md", "CONTRIBUTING.md", *MY_FILES] + [f"docs/{n}" for n in names if n != "README.md"]:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert not any(o in text for o in old), rel
    # Keep the project prefix: mem-bench/docs/MODULES.md is not docs/MODULES.md.
    for link in re.findall(r"(?:[A-Za-z0-9_.-]+/)*docs/(?:[A-Za-z0-9_.-]+/)*[A-Za-z0-9_.-]+\.md",
                           (ROOT / "README.md").read_text(encoding="utf-8")):
        assert (ROOT / link).is_file(), link


# ---------------------------------------------------------------- S-23 第三方许可

def test_s23_license_texts_present_and_checked(tmp_path):
    assert check_package.check_licenses(str(ROOT)) == []
    assert "Apache License" in (ROOT / "LICENSES/Apache-2.0.txt").read_text(encoding="utf-8")
    assert "Attribution-ShareAlike 4.0" in (ROOT / "LICENSES/CC-BY-SA-4.0.txt").read_text(encoding="utf-8")
    assert "Copyright (c) 2021 Exercism" in (ROOT / "LICENSES/MIT-Exercism.txt").read_text(encoding="utf-8")
    head = (ROOT / "LICENSE").read_text(encoding="utf-8").splitlines()[0]
    assert "代码" in head and "MIT" in head and "NOTICE" in head
    zpath = tmp_path / "p.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        for rel in check_package.REQUIRED_LICENSES[:-1]:
            z.writestr("top/" + rel, "x")
    with zipfile.ZipFile(zpath) as z:
        bad = check_package.check_licenses(str(ROOT), z)
    assert any("CC-BY-SA-4.0" in b for b in bad)


# ---------------------------------------------------------------- HTML：评分卡载荷与表头

def test_html_reads_wrapped_scorecard_and_new_headers():
    sc = scorecard.compute(_scores(), {}, "std", n_boot=50)
    page = html_report.render_html({"meta": {"min_items": 30}}, {"result": sc, "adjust": "none",
                                                                 "adjust_label": scorecard.ADJUST_LABEL["none"]})
    payload = json.loads(re.search(r'id="report-data" type="application/json">(.*?)</script>', page, re.S).group(1))
    assert set(payload["scorecard"]["axes"]) == {"std", "ptc"}
    assert "按独立簇符号检验 b/c, p" in page and "样本不足" in page and "评分卡多重比较" in page
