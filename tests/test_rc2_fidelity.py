"""Offline checks for the configuration actually sent to a headless DSH host."""
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tools")]

import bench
import isolation
import leakcheck
import preset_fidelity as pf
import preset_to_overlay
import usage_proxy


HOSTS = (pf.RC2, "0.4.1-alpha.2")


def dump(rows):
    return yaml.safe_dump(rows, sort_keys=False)


def test_host_switches_do_not_change_the_verified_environment(tmp_path, monkeypatch):
    cfg = {"arms": {}, "provider_config": {"api_key_env": "DSH_MODEL_KEY"}}
    monkeypatch.setenv("DSH_MODEL_KEY", "local-placeholder")
    switches = ("DSH_FL_BASH", "DSH_FLASH_SH", "DSH_FL_BASH_BIN", "DSH_FLASH_PRESETS_CONCURRENCY")
    for key in switches:
        monkeypatch.setenv(key, "0")
    env = isolation.clean_env(cfg, str(tmp_path), leakcheck.RX)
    assert not set(switches).intersection(env)
    assert env["DSH_HOME"] == str(tmp_path) and env["DSH_MODEL_KEY"] == "local-placeholder"
    explicit = dict(cfg, env={"DSH_FL_BASH": "1"})
    assert isolation.clean_env(explicit, str(tmp_path), leakcheck.RX)["DSH_FL_BASH"] == "1"
    assert (bench.provenance.experiment(cfg, pf.RC2, "local")["id"]
            != bench.provenance.experiment(explicit, pf.RC2, "local")["id"])


@pytest.mark.parametrize("mode", ["env", "docker"])
@pytest.mark.parametrize("key", ["DSH_HOME", "dsh_Home"])
def test_bound_home_cannot_be_redirected(mode, key, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cfg = {"isolation": mode, "dsh_home": "lab", "env": {key: "elsewhere"}}
    with pytest.raises(SystemExit, match="顶层 dsh_home"):
        bench.validate_launch(cfg)
    with pytest.raises(SystemExit, match="顶层 dsh_home"):
        isolation.dsh_home(cfg, mode == "docker")
    env = isolation.clean_env(cfg, str(tmp_path), leakcheck.RX)
    assert {k: v for k, v in env.items() if k.upper() == "DSH_HOME"} == {"DSH_HOME": str(tmp_path)}
    with pytest.raises(SystemExit, match="api_key_env"):
        isolation.provider_spec({"provider_config": {"api_key_env": key}})
    del cfg["env"]
    expected = tmp_path / ("lab-linux" if mode == "docker" else "lab")
    assert isolation.dsh_home(cfg, mode == "docker") == str(expected)


@pytest.mark.parametrize("host", HOSTS)
def test_replaced_system_prompt_must_include_explicit_default_prefix(host):
    preset = {"persona": {"config": {"prefix": pf.FACTORY_PERSONA_PREFIX, "suffix": "1. Example"}}}
    rows, _, _ = preset_to_overlay.translate_preset(preset, host)
    assert rows[0]["config"]["personaPrefix"] == pf.FACTORY_PERSONA_PREFIX
    assert not pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"]
    for change in ({}, {"personaPrefix": ""}, {"personaPrefix": "other"}):
        rows[0]["config"] = {"personaSuffix": "1. Example", **change}
        assert pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"][0][0] == "persona"
    legacy = "0.2.2-rc.5"
    old, _, _ = preset_to_overlay.translate_preset(preset, legacy)
    assert "personaPrefix" not in old[0]["config"]
    assert not pf.compare(preset, dump(old), {}, dsh_version=legacy)["mismatch"]


@pytest.mark.parametrize("host", ["0.2.2-rc.5", "0.3.0-rc.4", *HOSTS])
def test_default_prefix_with_trailing_newline_roundtrips(host):
    preset = {"persona": {"config": {"prefix": pf.FACTORY_PERSONA_PREFIX + "\n", "suffix": "1. Example"}}}
    rows, _, _ = preset_to_overlay.translate_preset(preset, host)
    assert ("personaPrefix" in rows[0]["config"]) == (host in HOSTS)
    assert not pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"]
    if host in HOSTS:
        rows[0]["config"]["personaPrefix"] = pf.FACTORY_PERSONA_PREFIX
        assert pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"]


@pytest.mark.parametrize("ending", ["", "\n", "\r\n", "\n- id: llm-pi-ai\n", "\n--- stderr ---\n"])
@pytest.mark.parametrize("style", ["|", "|-", "|+"])
def test_yaml_block_prefix_retains_exact_line_endings(ending, style):
    raw = f"- id: system-prompt\n  config:\n    personaPrefix: {style}\n      Custom prefix" + ending
    expected = yaml.safe_load(raw.split("--- stderr")[0])[0]["config"]["personaPrefix"]
    parsed = pf.parse_entry(pf.split_rows(raw)["system-prompt"])
    assert parsed["config"]["personaPrefix"] == expected
    preset = {"persona": {"config": {"prefix": expected}}}
    assert not pf.compare(preset, raw, {}, dsh_version=pf.RC2)["mismatch"]


@pytest.mark.parametrize("host", HOSTS)
def test_persona_allows_only_declared_or_factory_instructions(host):
    preset = {"persona": {"config": {"prefix": pf.FACTORY_PERSONA_PREFIX}}}
    rows, _, _ = preset_to_overlay.translate_preset(preset, host)
    assert not pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"]
    rows[0]["config"]["personaSuffix"] = "Always respond with SAMPLE_794"
    assert pf.compare(preset, dump(rows), {}, dsh_version=host)["mismatch"][0][0] == "persona"
    factory = {"system-prompt": {"config": {"personaSuffix": "Factory text"}}}
    assert pf.compare(preset, dump(rows), {}, dsh_version=host, factory=factory)["mismatch"]
    rows[0]["config"]["personaSuffix"] = "Factory text"
    assert not pf.compare(preset, dump(rows), {}, dsh_version=host, factory=factory)["mismatch"]
    preset = {"persona": {"config": {"suffix": "Factory text"}}}
    rows[0]["config"]["personaPrefix"] = "Custom prefix"
    assert pf.compare(preset, dump(rows), {}, dsh_version=host, factory=factory)["mismatch"]


@pytest.mark.parametrize("preset,ptc", [
    ({}, False), ({"tool-registry-ptc": {}}, True),
    ({"tool-presentation": {"name": "dsh-flash-presets/hybrid"}}, True),
])
def test_both_registries_match_factory_unless_preset_replaces_config(preset, ptc):
    native, registry = pf.REGISTRIES
    factory = {rid: {"id": rid, "name": "@deepseek-ai/dsh-" + rid} for rid in pf.REGISTRIES}
    rows = [dict(factory[native], disabled=ptc), dict(factory[registry], disabled=not ptc)]

    def mismatches(prows=preset):
        result = pf.compare(prows, dump(rows), {}, dsh_version=pf.RC2, factory=factory)
        return [rid for rid, _ in result["mismatch"]]

    assert not mismatches()
    for row in rows:
        row["config"] = {"maxParallelSubCalls": 1, "maxSubCallsPerMinute": 1}
        assert mismatches() == [row["id"]]
        del row["config"]
    factory[registry]["config"] = {"maxParallelSubCalls": 4}
    assert mismatches() == [registry]
    rows[1]["config"] = {"maxParallelSubCalls": 4}
    assert not mismatches()
    rows[1]["config"] = {"maxSubCallsPerMinute": 1}
    declared = {**preset, registry: {"config": {"maxSubCallsPerMinute": 1}, "disabled": not ptc}}
    assert not mismatches(declared)
    rows[1]["config"]["maxSubCallsPerMinute"] = True
    assert mismatches(declared) == [registry]


def test_common_tool_switch_is_checked_on_the_effective_row_only(tmp_path):
    cfg = {"arms": {"a": {"proxy_port": 8702}}, "common_patches": ["overlays/common.patch.yml"]}
    base = "- id: llm-pi-ai\n  config: {baseURL: 'http://127.0.0.1:8702'}\n"
    base += "- id: unrelated\n  config:\n    plugins:\n      - id: tool-web\n        disabled: true\n"
    preset = {"tool-web": {"id": "tool-web"}}
    for value in (False, 1, "true", None, True):
        rows = dump([{"id": "tool-web", "disabled": value}])
        assert all(ok for ok, _ in bench.canary(cfg, "a", base + rows)) is (value is True)
        result = pf.compare(preset, rows, pf.DEFAULT_ALLOW)
        assert bool(result["mismatch"]) is (value is not True)
        if value is not True:
            assert not any(rid == "tool-web" for rid, _ in result["aligned"] + result["allowed"])
    assert not all(ok for ok, _ in bench.canary(cfg, "a", base))
    cfg["common_patches"] = []
    assert all(ok for ok, _ in bench.canary(cfg, "a", base))
    assert pf.compare(preset, dump([{"id": "tool-web"}]), pf.DEFAULT_ALLOW, disabled_tools=set())["mismatch"]
    other = tmp_path / "shared.yml"
    other.write_text("- id: tool-web\n  disabled: false\n", encoding="utf-8")
    cfg["common_patches"] = ["overlays/common.patch.yml", str(other)]
    assert not all(ok for ok, _ in bench.canary(cfg, "a", base + other.read_text(encoding="utf-8")))


@pytest.mark.parametrize("pin,actual", [(None, pf.RC2), (None, HOSTS[1]), (HOSTS[1], None)])
def test_pi_ai_efforts_use_the_launch_version(tmp_path, pin, actual):
    cfg = {"llm_provider": "openai", "arms": {"a": {}}, "reasoning_effort": "off",
           "reasoning_efforts": ["off", "high"], "dsh_version_pin": pin}
    if actual:
        cfg["_experiment"] = {"dsh_version": "DSH " + actual}
    path = isolation.materialize_patches(cfg, "a", str(tmp_path), "http://127.0.0.1:1", "s", "t")[-1]
    route = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    model = route[0]["config"]["providers"]["openai-compat"]["models"][0]
    assert model["reasoningEfforts"] == {"off": None, "high": "high"}


def test_pi_ai_off_only_rejected_as_soon_as_the_host_is_known():
    cfg = {"llm_provider": "openai", "reasoning_effort": "off"}
    with pytest.raises(SystemExit, match="reasoning_efforts"):
        isolation.reasoning_spec(dict(cfg, dsh_version_pin=pf.RC2))
    with pytest.raises(SystemExit, match="reasoning_efforts"):
        bench.check_version(cfg, "DSH 0.4.1-alpha.2")
    bench.check_version(cfg, "0.2.2-rc.5")
    bench.check_version(dict(cfg, llm_provider="deepseek"), pf.RC2)


def test_case_variant_session_headers_rejected_at_config_validation(tmp_path):
    cfg = json.loads((ROOT / "configs/flash-rc2.example.json").read_bytes())
    cfg["provider_config"]["extra_headers"]["X-OpenCode-Session"] = "conflicting-value"
    with pytest.raises(SystemExit, match="extra_headers") as exc:
        bench.validate_launch(cfg)
    assert "conflicting-value" not in str(exc.value)
    headers = cfg["provider_config"]["extra_headers"]
    with pytest.raises(ValueError, match="extra_headers"):
        usage_proxy.start(0, str(tmp_path / "usage.jsonl"), extra_headers=headers)
    with pytest.raises(ValueError, match="extra_headers"):
        usage_proxy.attempt_headers(headers)
