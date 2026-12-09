"""Identities for recorded experiments and grading criteria."""
import hashlib
import json
import os
from urllib.parse import urlsplit, urlunsplit

import isolation


def digest(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def file_digest(path):
    with open(path, "rb") as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
        return h.hexdigest()


def experiment(cfg, dsh_version, launcher_id):
    spec = isolation.provider_spec(cfg)
    upstream = cfg.get("upstream") or spec["default_upstream"]
    url = urlsplit(upstream)
    safe_upstream = urlunsplit((url.scheme, url.netloc.rsplit("@", 1)[-1], "", "", ""))
    docker = cfg.get("isolation", "env") == "docker"
    common = {
        "provider": spec,
        "upstream": upstream,
        "model": cfg.get("model") or spec["default_model"],
        "model_version_expected": cfg.get("model_version_expected"),
        "dsh_version": dsh_version,
        "launcher": launcher_id,
        "dsh_version_pin": cfg.get("dsh_version_pin") or None,
        "isolation": cfg.get("isolation", "env"),
        "permission_mode": cfg.get("permission_mode", "danger-full-access"),
        "block_network_env": cfg.get("block_network_env", True),
        "env": cfg.get("env") or {},
        "seed": cfg.get("seed"),
        "stagger_arms": bool(cfg.get("stagger_arms", True)),
        "patches": patch_digests(cfg.get("common_patches") or []),
    }
    # 审计 R-19：reasoning effort 是实验条件。只在固定了档位时才进 common，
    # 这样没设这个键的老配置实验 id 不变（续跑不受影响）；没设时记录里明确写 provider 默认档。
    effort, efforts = isolation.reasoning_spec(cfg)
    if effort:
        common["reasoning_effort"] = effort
        common["reasoning_efforts"] = efforts
    arms = {}
    for name, arm in cfg.get("arms", {}).items():
        profile = arm.get("profile")
        if not profile and os.path.isfile(isolation.profiles_file()):
            with open(isolation.profiles_file(), encoding="utf-8") as f:
                profile = json.load(f).get(name)
        profile_dir = os.path.join(isolation.dsh_home(cfg, docker), "profiles", profile or "")
        arms[name] = {
            "profile": profile,
            "preset": arm.get("preset"),
            "plugins": arm.get("plugins") or [],
            "patches": patch_digests(arm.get("patches") or []),
            "installed": {f: file_digest(os.path.join(profile_dir, f))
                          for f in ("package.json", "package-lock.json")
                          if profile and os.path.isfile(os.path.join(profile_dir, f))},
        }
    return {
        "id": digest([1, common, arms, list(arms) if common["stagger_arms"] else []]),
        "environment_id": digest([1, common]),
        "provider": spec["kind"],
        "upstream": safe_upstream,
        "model": common["model"],
        "model_version_expected": common["model_version_expected"],
        "dsh_version": dsh_version,
        "reasoning_effort": effort,
        "reasoning_effort_mode": "pinned" if effort else "provider-default",
        "reasoning_effort_label": effort or "provider 默认档",
    }


def patch_digests(paths):
    return [digest(text) for text in isolation.patch_texts(paths)]


def experiment_id(row):
    return (row.get("experiment") or {}).get("id") or "legacy"


def select_experiment(records, requested=None):
    ids = {experiment_id(row) for row in records}
    known = ids - {"legacy"}
    if requested is None and len(known) > 1:
        raise SystemExit("结果包含多个实验，请用 --experiment 选择：" + "、".join(sorted(known)))
    return requested or next(iter(known), "legacy")


def grading_key(row):
    if row.get("grading_id"):
        return row["grading_id"]
    detail = row.get("detail") or {}
    if detail.get("mode") == "structural_only":
        return "legacy:structural"
    if detail.get("schema") in ("office_v5", "office_v5.5"):
        return "legacy:" + detail["schema"]
    return "legacy:unspecified"
