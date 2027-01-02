"""RC2 headless compatibility and the predeclared paired comparison."""
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(ROOT / "tools"))

import answers
import bench
import grade
import isolation
import launch_probe
import preset_fidelity as pf
import preset_to_overlay
import provenance
import suites
import usage_proxy


def example():
    return json.loads((ROOT / "configs/flash-rc2.example.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("plugins, available, expected", [(True, False, 1), (True, True, 0), (False, False, 0)])
def test_doctor_checks_pnpm_on_the_setup_path(monkeypatch, capsys, tmp_path, plugins, available, expected):
    cfg = example()
    cfg.update(dsh_command=["node", "node_modules/@deepseek-ai/dsh/lib/bin.js"], dsh_home=str(tmp_path / "h"))
    if not plugins:
        cfg["arms"]["lean-v3-5"]["plugins"] = []
    checked = []

    def which(name, path=None):
        if name == "pnpm":
            checked.append(path)
            return "pnpm.cmd" if available else None
        return name if name in ("node", "npm") and path is None else None

    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench, "port_free", lambda port: True)
    monkeypatch.setattr(bench, "sh", lambda *a, **kw: (0, "dsh " + pf.RC2, ""))
    monkeypatch.setattr(isolation, "path_hazards", lambda *a: [])
    monkeypatch.setattr(isolation, "clean_env", lambda *a: {"PATH": "filtered"})
    monkeypatch.setattr(bench.shutil, "which", which)
    assert bench.cmd_doctor(None) == expected
    assert checked == (["filtered"] if plugins else [])
    assert ("pnpm" in capsys.readouterr().out) == plugins


def test_trusted_plan_is_fixed_before_grading():
    full = suites.load_suite("full")
    trusted = suites.load_suite("full-trusted")
    # 题单是静态预登记的。判分器的隔离模式变动时，用现行规则暴露题单漂移。
    excluded = set()
    for tid in full["task_ids"]:
        task = json.loads((ROOT / "tasks" / tid / "task.json").read_text(encoding="utf-8"))
        if task["grader"] not in {"polyglot_python", "repo_python", "polyglot_javascript"}:
            continue
        files = answers.hidden_from_pack(ROOT / "tasks", tid, use_env=False)
        if task["grader"] == "polyglot_javascript":
            if any(grade._js_mode(files[t].decode("utf-8")) == "inproc" for t in task["test_files"]):
                excluded.add(tid)
        else:
            sources = [{"source": files[t].decode("utf-8")} for t in task["test_files"] if t.endswith(".py")]
            if tid in grade._PY_CANDIDATE_EXPECTED_TASKS or not grade._py_rpc_eligible(sources):
                excluded.add(tid)
    assert trusted["task_ids"] == [tid for tid in full["task_ids"] if tid not in excluded]
    assert len(trusted["task_ids"]) == 108
    assert len({suites.cluster_of(t) for t in trusted["task_ids"]}) == 91
    cfg = example()
    stage = cfg["stages"]["stage1"]
    assert stage["arms"] == ["ptc", "lean-v3-5"]
    assert (stage["rep_from"], stage["rep_to"], cfg["grading"]) == (0, 3, "after")
    assert excluded == suites.DIAGNOSTIC_ONLY


def test_full_plan_cannot_be_relabelled_as_trusted(tmp_path):
    """相同的模拟成绩。旧账本故意不写 high_trust，排除依据必须包括历史题号。"""
    cfg = example()
    exp = {"id": "mock", "environment_id": "test", "dsh_version": pf.RC2,
           "model": cfg["model"], "model_version_expected": cfg["model_version_expected"]}

    def write_ledger(suite):
        tasks = suites.load_suite(suite)["task_ids"]
        plan = provenance.plan_stamp(cfg, tasks)
        with (tmp_path / "results_x.jsonl").open("w", encoding="utf8") as answers_file, \
                (tmp_path / "usage_x.jsonl").open("w", encoding="utf8") as usage_file:
            for tid in tasks:
                for arm in cfg["arms"]:
                    for rep in range(3):
                        rid = f"{tid}-{arm}-{rep}"
                        row = {"task_id": tid, "task_sha": "t", "grading_id": "g", "arm": arm, "rep": rep,
                               "rid": rid, "model": cfg["model"], "experiment": exp, "plan": plan, "host": "win32",
                               "status": "ok", "pass": True, "graded": True, "unverified": False, "resampled": 0,
                               "ts": 1, "wall_s": 1, "dimension": "test", "detail": {}}
                        usage = {"tag": rid, "status": 200, "resp_model": cfg["model"], "output_tokens": 1}
                        if (tid, arm, rep) != (tasks[0], "ptc", 0):
                            usage["input_tokens"] = 10
                        print(json.dumps(row), file=answers_file)
                        print(json.dumps(usage), file=usage_file)

    def report(suite):
        out = tmp_path / "data.json"
        subprocess.run([sys.executable, "-B", "-X", "utf8", str(ROOT / "bench/analyze.py"),
                        "--config", str(ROOT / "configs/flash-rc2.example.json"), "--suite", suite,
                        "--runs", str(tmp_path), "--out", "report.md", "--json-out", str(out)],
                       cwd=tmp_path, timeout=90, check=True)
        data = json.loads(out.read_bytes())
        pair = data["paired"][0]
        assert (pair["n_items"], pair["wall_n_items"], pair["cost_n_items"]) == (108, 108, 107)
        return pair, [h["low_trust"] for h in data["health"]]

    write_ledger("full")
    legacy, excluded = report("full")
    assert excluded == [15, 15] and "不下结论" in legacy["non_inferior"]
    relabelled, _ = report("full-trusted")
    assert "不下结论" in relabelled["non_inferior"]
    assert any("原计划" in issue for issue in relabelled["design_issues"])
    write_ledger("full-trusted")
    current, excluded = report("full-trusted")
    assert excluded == [0, 0] and current["non_inferior"] == "是"


def test_registry_and_active_persona_ignore_embedded_presets():
    cfg = {"arms": {"a": {"proxy_port": 8710, "expect": {
        "ptc": True, "rules": 1, "marker": "FLASH OPERATING RULES",
        "mustHave": {"tool-pwsh": "disabled: true"}}}}}
    dump = """- id: preset-other
  config:
    plugins:
      - id: tool-pwsh
        disabled: false
    suffix: |
      FLASH OPERATING RULES
      1. inactive
- id: system-prompt
  config:
    personaSuffix: |
      FLASH OPERATING RULES
      1. active
- id: tool-pwsh
  disabled: true
- id: tool-registry-native
  name: '@deepseek-ai/dsh-tool-registry-native'
  disabled: true
- id: tool-registry-ptc
  name: '@deepseek-ai/dsh-tool-registry-ptc'
  disabled: false
- id: llm-pi-ai
  config:
    baseURL: http://127.0.0.1:8710
"""
    assert all(ok for ok, _ in bench.canary(cfg, "a", dump))
    assert not all(ok for ok, _ in bench.canary(cfg, "a", dump.replace("1. active", "missing")))
    assert not pf.ptc_on(dump.replace("disabled: true", "disabled: false"))
    assert not pf.ptc_on(dump.replace("@deepseek-ai/dsh-tool-registry-ptc", "other"))
    assert pf.preset_wants_ptc({"tool-registry-ptc": {}})


def test_rc2_overlay_moves_hybrid_to_registry_and_drops_only_disabled_workflows():
    preset = {"tool-presentation": {"name": "dsh-flash-presets/hybrid"},
              "tool-workflow": {"disabled": True}, "workflow-ptc": {"disabled": False}}
    rows, expect, _ = preset_to_overlay.translate_preset(preset, pf.RC2)
    assert {r["id"]: r["disabled"] for r in rows} == {
        "tool-registry-native": True, "tool-registry-ptc": False, "workflow-ptc": False}
    assert expect["ptc"] and "tool-workflow" not in expect["mustHave"]
    legacy, _, _ = preset_to_overlay.translate_preset(preset, "0.2.2-rc.5")
    assert "tool-executor-ptc" in {row["id"] for row in legacy}
    assert "tool-workflow" in {row["id"] for row in legacy}


def test_rc2_bundle_matches_factory_defaults_and_only_omits_removed_workflows():
    prows = {"tool-workflow": {"disabled": True}, "workflow-ptc": {"disabled": False},
             "tool-subagent-control": {}, "tool-pwsh": {"disabled": False}}
    factory = {"tool-subagent-control": {"config": {"interrupt": False}}}
    bundle = {"flash-presets": {"config": {"preferFlBash": {"enabled": True}}},
              "fl-bash": {"config": {"enabled": True}}}
    expected = pf.rc2_flash_rows(prows, bundle, factory)
    assert "tool-workflow" not in expected and "workflow-ptc" in expected
    assert expected["tool-subagent-control"] == factory["tool-subagent-control"]
    assert expected["tool-pwsh"]["disabled"] and not prows["tool-pwsh"]["disabled"]
    bundle["fl-bash"]["disabled"] = True
    with pytest.raises(ValueError, match="fl_bash"):
        pf.rc2_flash_rows(prows, bundle, factory)


def test_shell_probe_checks_the_request_and_ignores_user_examples():
    req = {"tools": [{"type": "function", "function": {"name": "run_code"}}],
           "messages": [{"role": "system", "content": "tools.fl_bash: (args: {})"},
                        {"role": "user", "content": "tools.pwsh: (args: {})"}]}
    assert launch_probe.matches_ptc_shell(req, "fl_bash")
    assert not launch_probe.matches_ptc_shell(req, "pwsh")
    req["messages"][0]["content"] += "\ntools.pwsh: (args: {})"
    assert not launch_probe.matches_ptc_shell(req, "fl_bash")
    req["messages"][0]["content"] = "tools.fl_bash: (args: {})"
    assert not launch_probe.matches_ptc_shell(dict(req, tools=[None]), "fl_bash")
    assert not launch_probe.matches_ptc_shell(dict(req, messages=None), "fl_bash")
    assert not launch_probe.matches_ptc_shell(req, [])
    req["messages"][0]["content"] = "示例 tools.fl_bash: (args: {})"
    assert not launch_probe.matches_ptc_shell(req, "fl_bash")
    req["messages"][0] = {"role": "developer", "content": [
        {"type": "text", "text": "```ts\ntools.fl_bash: (args: {})\n```"}]}
    assert launch_probe.matches_ptc_shell(req, "fl_bash")
    req["tools"].append({"function": {"name": "read"}})
    assert not launch_probe.matches_ptc_shell(req, "fl_bash")


def test_rc2_reasoning_and_go_attempt_headers(tmp_path):
    cfg = example()
    cfg["arms"]["ptc"]["patches"] = []
    for pin, declaration in [(pf.RC2, {"off": None, "low": "low", "high": "high", "max": "max"}),
                             ("0.2.2-rc.5", ["off", "low", "high", "max"])]:
        cfg["dsh_version_pin"] = pin
        paths = isolation.materialize_patches(cfg, "ptc", str(tmp_path), "http://127.0.0.1:8702", "s", "t")
        route = yaml.safe_load(Path(paths[-1]).read_text(encoding="utf-8"))
        model = route[0]["config"]["providers"]["opencodego"]["models"][0]
        assert model["reasoningEfforts"] == declaration
        assert route[1]["config"]["reasoningEffort"] == "off"
    headers = cfg["provider_config"]["extra_headers"]
    first = usage_proxy.attempt_headers(headers, "/route-1")
    assert first == usage_proxy.attempt_headers(headers, "/route-1")
    assert first != usage_proxy.attempt_headers(headers, "/route-2")
    assert usage_proxy.attempt_headers(headers) != usage_proxy.attempt_headers(headers)
    assert "route-1" not in first["x-opencode-session"]
    assert headers["x-opencode-session"] == "{attempt}"
    fixed = {"x-opencode-session": "fixed", "user-agent": "test"}
    assert usage_proxy.attempt_headers(fixed) == fixed
