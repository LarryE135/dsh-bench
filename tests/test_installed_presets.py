"""Exercise canary and fidelity separately, including declared vs incidental bundle rows."""
import copy
import hashlib
import json
from pathlib import Path
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import bench  # noqa: E402
import preset_fidelity as pf  # noqa: E402


LEAN, BALANCE = pf.FLASH_PRESETS
HOST = "0.4.0-rc.2"
SKILL = {"id": "tool-skill", "name": "@deepseek-ai/dsh-tool-skill"}
SUFFIX = "FLASH OPERATING RULES\n1. First\n2. Second"


def dump(rows):
    return yaml.safe_dump(rows, sort_keys=False, width=1000)


def canary(rows, rules=2, **kwargs):
    expect = {"rules": rules, "marker": "FLASH OPERATING RULES", **kwargs}
    cfg = {"arms": {"candidate": {"expect": expect, "proxy_port": 8703}}}
    text = dump(rows + [{"id": "llm-deepseek", "config": {"baseURL": "http://127.0.0.1:8703"}}])
    return [msg for ok, msg in bench.canary(cfg, "candidate", text) if not ok]


def test_only_effective_prompt_and_top_level_parameters_count():
    nested = {"id": "preset-other", "config": {"plugins": [
        {"id": "persona", "config": {"suffix": "FLASH BALANCE RULES\n1. Inactive"}},
        {"id": "tool-subagent", "config": {"modelSelection": True}},
    ]}}
    active = {"id": "system-prompt", "config": {"personaSuffix": SUFFIX}}
    assert not canary([nested, active])
    assert not canary([nested], rules=0)
    assert canary([nested, active], mustHave={"tool-subagent": "modelSelection: true"})
    assert canary([active, copy.deepcopy(active)])
    assert canary([active], rules=0)
    # A matching inactive definition cannot compensate for a missing active prompt.
    nested["config"]["plugins"][0]["config"]["suffix"] = SUFFIX
    assert canary([nested])
    assert canary([nested, dict(active, disabled=True)])


@pytest.mark.parametrize("suffix", [
    "FLASH OPERATING RULES\n1. First", SUFFIX + "\n3. Third", SUFFIX.replace("2.", "1."),
    SUFFIX.replace("OPERATING", "BALANCE"), SUFFIX + "\nCORE RULES", ["not text"],
])
def test_bad_effective_prompt_rejected(suffix):
    assert canary([{"id": "system-prompt", "config": {"personaSuffix": suffix}}])


@pytest.fixture
def installed(tmp_path, monkeypatch):
    cfg = json.loads((ROOT / "configs/plugin-ab.example.json").read_bytes())
    arm = cfg["arms"]["lean-v3-5"]
    arm["profile"] = "sample"
    cfg["dsh_home"] = str(tmp_path)
    profile = tmp_path / "profiles" / "sample"
    package = profile / "node_modules" / pf.FLASH_PACKAGE
    (package / "presets").mkdir(parents=True)
    manifest = {"dependencies": {pf.FLASH_PACKAGE: pf.FLASH_VERSION},
                "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-headless", pf.FLASH_PACKAGE]}}}
    (profile / "package.json").write_text(json.dumps(manifest), encoding="utf8")
    meta = {"name": pf.FLASH_PACKAGE, "version": pf.FLASH_VERSION, "dsh": {"bundle": {"patch": "cordis.patch.yml"}}}
    (package / "package.json").write_text(json.dumps(meta), encoding="utf8")
    patch = []
    for key in (LEAN, BALANCE):
        registration = {"id": "preset-" + key, "name": "@deepseek-ai/dsh-agent-preset",
                        "config": {"id": key, "plugins": [dict(SKILL)]}}
        patch.append({"insert": [registration]})
        (package / "presets" / (key + ".patch.yml")).write_text(dump(patch[-1:]), encoding="utf8")
    patch.extend([
        {"insert": [{"id": "flash-presets", "name": pf.FLASH_PACKAGE, "config": {"planMode": {"enabled": True}}}]},
        {"insert": [{"id": "fl-bash", "name": pf.FLASH_PACKAGE + "/fl-bash", "config": {"enabled": True}}]},
        {"id": "tool-skill", "config": {"catalogDescriptionMaxLength": 60}},
        {"id": "session-log-deepseek", "disabled": True},
        {"id": "plugin-package-inventory-deepseek", "disabled": True},
    ])
    text = dump(patch)
    (package / "cordis.patch.yml").write_text(text, encoding="utf8")
    monkeypatch.setattr(pf, "FLASH_PATCH_SHA256", hashlib.sha256(text.encode()).hexdigest())
    return cfg, package, patch


@pytest.mark.parametrize("host", [HOST, "0.4.1-alpha.2"])
@pytest.mark.parametrize("key", [LEAN, BALANCE])
def test_installed_bundle_exact_rows_only(installed, host, key):
    cfg, _, patch = installed
    cfg["arms"]["lean-v3-5"]["preset"] = key
    expected = pf.flash_bundle_rows(cfg, "lean-v3-5", host)
    actual = {b["insert"][0]["id"]: b["insert"][0] for b in patch[:4]}
    actual["tool-skill"] = dict(SKILL, config={"catalogDescriptionMaxLength": 60})
    for rid in ["session-log-deepseek", "plugin-package-inventory-deepseek"]:
        actual[rid] = {"id": rid, "name": "@deepseek-ai/dsh-" + rid, "disabled": True}
    actual["session-log-deepseek"]["config"] = {"enabled": False}

    def mismatches(rows, bundle=expected):
        result = pf.compare({"tool-skill": SKILL}, dump(rows), {}, dsh_version=host, bundle_rows=bundle)
        return {rid for rid, _ in result["mismatch"]}

    rows = list(actual.values())
    assert not mismatches(rows)
    assert len(mismatches(rows, None)) == 5
    assert mismatches(rows + [{"id": "unrelated"}]) == {"unrelated"}
    with pytest.raises(ValueError, match="fl-bash"):
        mismatches(rows + [copy.deepcopy(actual["fl-bash"])])
    for rid in actual:
        assert mismatches([r for r in rows if r["id"] != rid]) == {rid}
    for rid, change in [
        ("fl-bash", {"name": "other"}), ("fl-bash", {"config": {"enabled": 1}}),
        ("flash-presets", {"disabled": True}), ("preset-" + key, {"config": {"id": "different"}}),
        ("tool-skill", {"config": {"catalogDescriptionMaxLength": 61}}),
        ("session-log-deepseek", {"config": {"enabled": True}}),
        ("plugin-package-inventory-deepseek", {"disabled": False}),
    ]:
        changed = copy.deepcopy(actual)
        changed[rid].update(change)
        assert mismatches(list(changed.values())) == {rid}


def test_rc2_bundle_is_version_pinned_and_cannot_replace_alpha2(installed, monkeypatch):
    cfg, package, _ = installed
    key = "lean-v3-5"
    arm = cfg["arms"][key]
    manifest = package / "package.json"
    data = json.loads(manifest.read_bytes())
    data["version"] = pf.RC2_FLASH_VERSION
    manifest.write_text(json.dumps(data), encoding="utf8")
    with pytest.raises(ValueError, match="版本"):
        pf.flash_bundle_rows(cfg, key, HOST)  # 配置要求 alpha2，安装的却是 alpha1。
    arm["plugins"] = [f"{pf.FLASH_PACKAGE}@{pf.RC2_FLASH_VERSION}"]
    with pytest.raises(ValueError, match="补丁"):
        pf.flash_bundle_rows(cfg, key, HOST)
    monkeypatch.setattr(pf, "RC2_FLASH_PATCH_SHA256", pf.FLASH_PATCH_SHA256)
    verified = pf.flash_bundle_rows(cfg, key, HOST)
    assert verified["tool-skill"]["config"] == {"catalogDescriptionMaxLength": 60}
    with pytest.raises(ValueError, match="alpha1"):
        pf.flash_bundle_rows(cfg, key, "0.4.1-alpha.2")
    arm["preset"] = BALANCE
    with pytest.raises(ValueError, match="alpha1"):
        pf.flash_bundle_rows(cfg, key, HOST)


def test_verify_installed_source_profile_and_host(installed):
    cfg, package, _ = installed
    arm = cfg["arms"]["lean-v3-5"]
    with pytest.raises(ValueError, match="DSH"):
        pf.flash_bundle_rows(cfg, "lean-v3-5", "0.4.2")
    for file, match in [
        (package / "cordis.patch.yml", "补丁"),
        (package / "presets" / (LEAN + ".patch.yml"), "预设文件"),
        (package / "package.json", "组合包"),
        (package.parents[1] / "package.json", "唯一注册"),
    ]:
        original = file.read_bytes()
        file.write_text("{}", encoding="utf8")
        with pytest.raises(ValueError, match=match):
            pf.flash_bundle_rows(cfg, "lean-v3-5", HOST)
        file.write_bytes(original)
    arm["plugins"] = []
    assert not pf.uses_flash_bundle(arm)
    arm["plugins"] = [pf.FLASH_PACKAGE + "@0.4.5"]
    assert not pf.uses_flash_bundle(arm)


def test_policy_and_experiment_distinguish_bundle_from_preset(installed, monkeypatch):
    cfg, _, _ = installed
    monkeypatch.setattr(bench.provenance, "suite_digest", lambda *_: "tasks")
    arm = cfg["arms"]["lean-v3-5"]
    cfg = {"arms": {"lean": arm}, "dsh_home": cfg["dsh_home"]}
    arm["patches"] = []
    policy = bench.setup_policy(cfg)
    full_id = bench.provenance.experiment(cfg, HOST, "offline")["id"]
    monkeypatch.setattr(pf, "FLASH_PATCH_SHA256", "updated")
    assert policy != bench.setup_policy(cfg)
    arm["plugins"] = []
    assert full_id != bench.provenance.experiment(cfg, HOST, "offline")["id"]
