"""Offline regressions for admission, dispatch, and ledger maintenance."""
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace as NS

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import bench, external_suite, integrity, isolation, launch_probe, preset_fidelity as pf, provenance, run_bench  # noqa: E402


def write_rows(path, *rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


@pytest.mark.parametrize("field", ["", "  disabled: false\n", "  disabled: 1\n", "  disabled: true\n"])
def test_common_web_constraint_is_independent_of_preset_and_exception(field):
    actual = "- id: tool-web\n" + field
    allowed = {"tool-web": "off in every arm"}
    preset = {"tool-web": {"id": "tool-web", "disabled": False}}
    mismatches = pf.compare(preset, actual, allowed)["mismatch"]
    checks = bench.canary({"arms": {"A": {"proxy_port": 8000}}}, "A", actual + "- id: agent\n  server: 127.0.0.1:8000\n")
    assert bool(mismatches) == (field != "  disabled: true\n")
    assert all(ok for ok, _ in checks) == (not mismatches)
    duplicate = actual + "- id: tool-web\n  disabled: true\n"
    assert not all(ok for ok, _ in bench.canary({"arms": {"A": {}}}, "A", duplicate))


def test_model_visible_web_capability_and_user_text():
    assert launch_probe.exposes_web_tools({"tools": [{"function": {"name": "web_search"}}]})
    assert launch_probe.exposes_web_tools({"tools": [{"name": "web_fetch"}]})
    assert launch_probe.exposes_web_tools({"tools": [{"name": "run_code", "description": "tools.web_search(q)"}]})
    assert launch_probe.exposes_web_tools({"system": [{"text": "tools.web_fetch(url)"}]})
    assert not launch_probe.exposes_web_tools({"messages": [{"role": "user", "content": "tools.web_search"}]})
    assert not launch_probe.exposes_web_tools({"tools": [{"name": "run_code", "description": "tools.web_searcher"}]})


@pytest.mark.parametrize("tool", ["web_fetch", "web_search"])
def test_ptc_declaration_at_start_of_line(tool):
    declaration = f"tool declarations\n```ts\ntools.{tool}: (args: {{\n"
    assert launch_probe.exposes_web_tools({"system": declaration})
    assert launch_probe.exposes_web_tools({"messages": [
        {"role": "developer", "content": [{"type": "text", "text": declaration}]}]})
    assert not launch_probe.exposes_web_tools({"messages": [{"role": "user", "content": declaration}]})
    assert not launch_probe.exposes_web_tools({"system": f"mytools.{tool}"})


def test_disabled_factory_row_and_yaml_kinds():
    dump = "- id: team\n  disabled: true\n"
    for factory, bad in [({}, False), ({"team": {"disabled": True}}, False), ({"team": {}}, True)]:
        assert bool(pf.compare({}, dump, {}, factory=factory)["mismatch"]) == bad
    for left, right in [(True, 1), (False, 0), ({"nested": [False]}, {"nested": [0]})]:
        assert pf.config_diffs({"value": left}, {"value": right})
        assert not pf.config_diffs({"value": left}, {"value": left})


def test_bom_variant_is_local_only():
    assert pf.flash_patch_digests({"plugins": ["dsh-flash-presets@0.4.6-alpha2"]}) == (pf.FLASH_PATCH_SHA256,)
    assert set(pf.flash_patch_digests({"plugins": ["local.tgz"]})) == {pf.FLASH_PATCH_SHA256, pf.FLASH_BOM_PATCH_SHA256}
    original = (ROOT / "tests/fixtures/flash-compaction-alpha2.txt").read_text(encoding="utf-8").strip()
    expr = original.replace('JSON.parse(r)', 'JSON.parse(r.replace(/^\\uFEFF/,""))')
    assert expr != original
    expected = pf._flash_compaction("JS:" + original, "0.4.1-alpha.2", ())
    assert expected and pf._flash_compaction("JS:" + expr, "0.4.1-alpha.2", ()) == expected
    assert pf._flash_compaction("JS:" + expr + "x", "0.4.1-alpha.2", ()) is None


@pytest.mark.parametrize("provider,tail", [
    ("deepseek", "/v1/messages"), ("anthropic", "/api/v1/messages"),
    ("wb", "/api/chat/completions"), ("openai", "/api/chat/completions"),
])
def test_probe_follows_gateway_unless_explicit(provider, tail):
    override = {"proxy_path_prefix": "/gateway/", "api_base_path": "/api/"}
    cfg = dict(llm_provider=provider, provider_config=override)
    spec = isolation.provider_spec(cfg)
    assert spec["probe_path"] == isolation.model_path(spec) == "/gateway" + tail
    override["probe_path"] = "/health"
    spec = isolation.provider_spec(cfg)
    assert spec["probe_path"] == "/health"
    assert isolation.model_path(spec) == "/gateway" + tail


@pytest.mark.parametrize("key", ["slots_per_arm", "slot_shards", "max_parallel"])
@pytest.mark.parametrize("layer", ["experiment", "run_conditions", "concurrency"])
def test_legacy_settings_checked_even_when_top_level_matches(key, layer):
    row = dict(arm="std", experiment={"id": "current"}, active_shards=1)
    row[key] = 2
    row.setdefault(layer, {})[key] = 3
    def check():
        return provenance.execution_conflicts([row], "current", {"max_parallel": 2}, {"std": 2}, 2)
    assert key in check()[0]
    row[layer][key] = 2
    assert not check()


def test_full_schedule_checked_before_first_run(monkeypatch):
    cfg = json.loads((ROOT / "config.example.json").read_bytes())
    monkeypatch.setattr(bench, "CONFIG", str(ROOT / "config.example.json"))
    cfg["final_stage"] = "stage2"
    cfg["stages"]["stage2"].update(rep_to=6, slots_per_arm=2)
    with pytest.raises(SystemExit, match="slots_per_arm"):
        bench.validate_launch(cfg)
    cfg["final_stage"] = "stage1"
    bench.validate_launch(cfg)
    cfg["final_stage"] = "stage2"
    cfg["stages"]["stage1"]["slots_per_arm"] = 1
    bench.validate_launch(cfg)


def test_low_rate_restores_only_after_clean_activity(tmp_path, monkeypatch):
    gate = bench.Gate({"_no_gate": True, "max_parallel": 4}, str(tmp_path))
    now = 1.0
    monkeypatch.setattr(bench.time, "monotonic", lambda: now)
    for i in range(20):
        gate.note(i >= 5)
    gate._adapt()
    assert gate.held == 2
    now += 610
    gate._adapt()
    assert gate.held == 2
    gate.note(False)
    gate.note(True)
    gate._adapt()
    assert gate.held == 2
    now += 610
    gate.note(True)
    gate._adapt()
    assert gate.held == 0


def test_second_proxy_failure_reports_started_work(tmp_path, monkeypatch, capsys):
    finished = threading.Event()
    def slot(*args, **kwargs):
        finished.set()
        return 1
    def start(port, *args, **kwargs):
        if port == 8002:
            assert finished.wait(timeout=3)
            raise OSError("mock startup")
        return NS(shutdown=lambda: None, server_close=lambda: None)

    cfg = dict(arms={"A": {"proxy_port": 8001}, "B": {"proxy_port": 8002}}, model="m",
               max_parallel=2, _no_gate=True, _experiment={"id": "test"})
    monkeypatch.setattr(bench, "port_free", lambda port: True)
    monkeypatch.setattr(bench, "install_console_close_handler", lambda *a: None)
    monkeypatch.setattr(bench, "interrupt_all", lambda *a: None)
    monkeypatch.setattr(bench.usage_proxy, "start", start)
    monkeypatch.setattr(bench.usage_proxy, "drain", lambda *a, **kw: None)
    monkeypatch.setattr(run_bench, "run_slot", slot)
    monkeypatch.setattr(bench.time, "sleep", lambda *_: None)
    monkeypatch.setattr(external_suite, "task_fingerprint", lambda *a: "s")
    ok = bench._run_slots_locked(cfg, [("A", [0]), ("B", [0])], "all", str(tmp_path), None, str(tmp_path),
                                 False, threading.Event(), [], [], set(), {}, "manual",
                                 [dict(task_id="x", source="synthetic", grader="exact_int")])
    assert not ok and finished.is_set()
    assert "已有 1 个槽启动" in capsys.readouterr().out

def record(**kwargs):
    row = dict(arm="std", rep=0, task_id="T", rid="rid", status="ok", graded=True,
               experiment={"id": "exp"}, task_sha="hash", ts=1, unverified=False, resampled=0)
    return dict(row, **kwargs)


@pytest.mark.parametrize("bad", [{"unverified": True}, {"resampled": 1}])
def test_existing_quality_limit_is_shown_in_plan(tmp_path, monkeypatch, capsys, bad):
    cfg = dict(_experiment={"id": "exp"}, _plan={"final_stage": "stage1"})
    monkeypatch.setattr(external_suite, "task_fingerprint", lambda *_: "hash")
    write_rows(tmp_path / "attempts_a.jsonl", record(host=isolation.host_platform(cfg), plan=cfg["_plan"], **bad))
    pending = bench.pending_grid(cfg, [("std", [0, 1])], [{"task_id": "T"}], str(tmp_path), str(tmp_path))
    assert pending == {("std", "T", 1, "hash")}
    assert "std 已有 1 格限制正式结论" in capsys.readouterr().out


def test_prior_stage_warning_does_not_change_subset_budget(tmp_path, monkeypatch, capsys):
    cfg = dict(_experiment={"id": "exp"}, _plan={"final_stage": "stage2",
               "schedule": {"std": [["stage1", 0, 1], ["stage2", 1, 2]]}})
    monkeypatch.setattr(external_suite, "task_fingerprint", lambda *_: "hash")
    prior = record(host=isolation.host_platform(cfg), plan=cfg["_plan"], unverified=True, task_id="previous")
    write_rows(tmp_path / "attempts_a.jsonl", prior, dict(prior, rid="past", rep=9))
    pending = bench.pending_grid(cfg, [("std", [1])], [{"task_id": "T"}], str(tmp_path), str(tmp_path))
    assert pending == {("std", "T", 1, "hash")}
    assert "std 已有 1 格限制正式结论" in capsys.readouterr().out


@pytest.mark.parametrize("status", ["timeout", "provider_error"])
def test_retry_uses_original_status_with_single_resampling(tmp_path, monkeypatch, status):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    src = tmp_path / "attempts_a.jsonl"
    scores = tmp_path / "results_a.jsonl"
    old = tmp_path / "_forgotten.jsonl"
    old.write_text(json.dumps(record(rid="other", rep=1)), encoding="utf-8")
    write_rows(src, record(status=status, graded=status == "timeout"))
    write_rows(scores, record(status="work_missing" if status == "timeout" else status, graded=False))
    args = NS(runs=".", status=status, dry_run=False, purge_logs=False, i_know_this_biases=False)
    if status == "timeout":
        assert bench.cmd_retry(args) == 2 and src.stat().st_size and scores.stat().st_size
        args.i_know_this_biases = True
    assert bench.cmd_retry(args) == 0
    assert not scores.read_bytes() and not src.read_bytes()
    assert len(list(integrity.iter_jsonl(str(old)))) == 3
    counts = run_bench.forgotten_counts(str(tmp_path), "std", "exp", {"T": "hash"})
    assert counts.get(("T", 0), 0) == int(status == "timeout")
    assert counts["T", 1] == 1


def test_retry_work_missing_cannot_discard_good_original(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    src, scores = tmp_path / "attempts_a.jsonl", tmp_path / "results_a.jsonl"
    write_rows(src, record())
    write_rows(scores, record(status="work_missing", graded=False))
    original = src.read_bytes(), scores.read_bytes()
    args = NS(runs=".", status="work_missing", dry_run=False, purge_logs=True, i_know_this_biases=True)
    assert bench.cmd_retry(args) == 2
    assert original == (src.read_bytes(), scores.read_bytes())
    assert not (tmp_path / "_forgotten.jsonl").exists()


def test_forget_external_batch_keeps_foreign_row_and_valid_history(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "CONFIG", str(tmp_path / "cfg.json"))
    task_dir = tmp_path / "suite" / "T"
    (task_dir / "inputs").mkdir(parents=True)
    (task_dir / "prompt.md").write_text("Deliver out.csv", encoding="utf-8")
    (task_dir / "task_manifest.json").write_text(json.dumps(dict(task_id="T", outputs={"out.csv": {}})), encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(task_dir)))
    src = tmp_path / "attempts_a.jsonl"
    write_rows(src, record(task_sha=sha), record(rid="another"))
    old = tmp_path / "_forgotten.jsonl"
    old.write_text(json.dumps(record(rid="history")), encoding="utf-8")
    args = NS(runs=".", batch="base", suite_dir=str(task_dir.parent), prefix=["T"])
    assert bench.cmd_forget(args) == 1
    args.batch = "external"
    assert bench.cmd_forget(args) == 0
    assert [r["rid"] for r in integrity.iter_jsonl(str(src))] == ["another"]
    assert [r["rid"] for r in integrity.iter_jsonl(str(old))] == ["history", "rid"]
    write_rows(src, record(task_sha=None))
    before = src.read_bytes()
    assert bench.cmd_forget(args) == 2 and src.read_bytes() == before


def test_status_ignores_suspended_score(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    p = tmp_path / "runs"
    p.mkdir()
    row = {**record(), "pass": True}
    write_rows(p / "results_a.jsonl", row)
    write_rows(p / "_regrade_failures.jsonl", {"stale_score": provenance.digest(row)})
    bench.cmd_status(None)
    report = capsys.readouterr().out
    assert "1 份答卷待评分" in report and "对 0" in report


@pytest.mark.parametrize("structural", [False, True])
def test_manual_smoke_never_grades_but_checks_model_evidence(tmp_path, monkeypatch, structural, capsys):
    td = tmp_path / "tasks" / "T"
    td.mkdir(parents=True)
    (td / "task.json").write_text(json.dumps(dict(task_id="T", grader="exact_int")), encoding="utf-8")
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(td)))
    p = tmp_path / "runs_smoke"
    p.mkdir()
    row = record(task_sha=sha, events={"source": "events"}, model="m")
    write_rows(p / "attempts_a.jsonl", row)
    if structural:
        write_rows(p / "results_a.jsonl", dict(row, grade_status="structural_only", structural_pass=True, graded=False))
    cfg = dict(arms={"std": {"proxy_port": 8701}}, grading="manual", model="m", model_version_expected="m",
               smoke_tasks=["T"], seed=1, _experiment={"id": "exp"})
    monkeypatch.setattr(bench, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(td.parent))
    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench, "run_slots", lambda *a, **kw: True)
    monkeypatch.setattr(bench, "grade_runs_dir", lambda *a, **kw: pytest.fail("manual invoked grading"))
    for name, expected in (("m", 0), ("other", 1)):
        write_rows(p / "usage_a.jsonl", dict(tag="rid", status=200, input_tokens=20, output_tokens=2, resp_model=name))
        assert bench.cmd_smoke(NS(arms=None)) == expected
    assert ("结构通过" if structural else "待评分") in capsys.readouterr().out
