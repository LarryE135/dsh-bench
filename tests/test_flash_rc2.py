"""RC2 headless compatibility and the predeclared paired comparison."""
import json
from pathlib import Path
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
import suites
import usage_proxy


def example():
    return json.loads((ROOT / "configs/flash-rc2.example.json").read_text(encoding="utf-8"))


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


def test_flash_package_rows_are_verified_against_the_installed_bundle(tmp_path):
    preset = tmp_path / "presets" / "flash.patch.yml"
    preset.parent.mkdir()
    preset.touch()
    rows = [{"id": "preset-" + pf.FLASH_LEAN + suffix, "name": "@deepseek-ai/dsh-agent-preset"}
            for suffix in ("", "-balance")]
    rows.extend([{"id": "flash-presets", "name": "dsh-flash-presets"},
                 {"id": "fl-bash", "name": "dsh-flash-presets/fl-bash", "config": {"enabled": True}}])
    skill = {"id": "tool-skill", "config": {"catalogDescriptionMaxLength": 60}}
    (tmp_path / "cordis.patch.yml").write_text(yaml.safe_dump([{"insert": rows}, skill]), encoding="utf-8")
    bundle = pf.flash_bundle(preset)
    dump = yaml.safe_dump(rows + [skill], sort_keys=False)
    expected = pf.flash_headless_rows({"tool-workflow": {"disabled": True}}, bundle, {}, pf.split_rows(dump))
    assert not pf.compare(expected, dump, {})["mismatch"]
    assert pf.compare(expected, dump.replace("60", "90"), {})["mismatch"]
    with pytest.raises(ValueError, match="fl-bash"):
        pf.flash_headless_rows({}, bundle, {}, pf.split_rows(dump.replace("dsh-flash-presets/fl-bash", "other")))


def test_shell_probe_checks_the_request_and_ignores_user_examples():
    req = {"tools": [{"function": {"name": "run_code"}}],
           "messages": [{"role": "system", "content": "tools.fl_bash: (args: {})"},
                        {"role": "user", "content": "tools.pwsh: (args: {})"}]}
    assert launch_probe.matches_ptc_shell(req, "fl_bash")
    assert not launch_probe.matches_ptc_shell(req, "pwsh")
    req["messages"][0]["content"] += "\ntools.pwsh: (args: {})"
    assert not launch_probe.matches_ptc_shell(req, "fl_bash")
    req["messages"][0]["content"] = "tools.fl_bash: (args: {})"
    assert not launch_probe.matches_ptc_shell(dict(req, tools=[None]), "fl_bash")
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
