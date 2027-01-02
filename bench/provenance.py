"""Identities for recorded experiments and grading criteria."""
import hashlib
import json
import os
import stat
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


def _is_link(st):
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)


def content_tree_digest(root, max_depth=64):
    """审计 RT-10：目录树实际内容哈希（相对路径 + 类型 + 文件内容 sha256；链接只记目标、绝不跟随）。"""
    rows = []
    stack = [(root, "", 0)]
    while stack:
        d, rel, depth = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as ex:
            rows.append([rel, "ERR", type(ex).__name__]); continue
        for e in entries:
            p = os.path.join(d, e.name)
            r = f"{rel}/{e.name}" if rel else e.name
            try:
                st = e.stat(follow_symlinks=False)
            except OSError as ex:
                rows.append([r, "ERR", type(ex).__name__]); continue
            if _is_link(st):
                try:
                    rows.append([r, "L", os.readlink(p)])
                except OSError:
                    rows.append([r, "L", ""])
            elif stat.S_ISDIR(st.st_mode):
                rows.append([r, "D"])
                if depth < max_depth:
                    stack.append((p, r, depth + 1))
            elif stat.S_ISREG(st.st_mode):
                try:
                    rows.append([r, "F", int(st.st_size), file_digest(p)])
                except OSError as ex:
                    rows.append([r, "ERR", type(ex).__name__])
            else:
                rows.append([r, "S"])
    return digest(sorted(rows, key=lambda x: x[0]))


def profile_dir(cfg, arm):
    """某臂 profile 目录（找不到 profile 名时返回空串，不把整个 profiles/ 当成它的内容）。"""
    name = arm.get("profile") if isinstance(arm, dict) else None
    if not name:
        return ""
    docker = cfg.get("isolation", "env") == "docker"
    return os.path.join(isolation.dsh_home(cfg, docker), "profiles", str(name))


def profile_content_digest(profile_dir_path):
    """审计 RT-10：绑定已安装插件/预设的实际内容——node_modules 整棵内容树 + profile 下预设 YAML + package 清单。"""
    if not profile_dir_path or not os.path.isdir(profile_dir_path):
        return {}
    out = {}
    manifest = {}
    for f in ("package.json", "package-lock.json"):
        p = os.path.join(profile_dir_path, f)
        if os.path.isfile(p):
            manifest[f] = file_digest(p)
    nm = os.path.join(profile_dir_path, "node_modules")
    if os.path.lexists(nm):
        try:
            nst = os.lstat(nm)
            if _is_link(nst):
                out["node_modules"] = "LINK:" + (os.readlink(nm) if os.path.islink(nm) else "reparse")
            elif stat.S_ISDIR(nst.st_mode):
                out["node_modules"] = content_tree_digest(nm)
        except OSError:
            out["node_modules"] = "UNREADABLE"
    presets = []
    for d, dirs, files in os.walk(profile_dir_path, followlinks=False):
        keep = []
        for x in sorted(dirs):
            p = os.path.join(d, x)
            if x == "node_modules":
                continue
            try:
                if _is_link(os.lstat(p)):
                    continue
            except OSError:
                continue
            keep.append(x)
        dirs[:] = keep
        for f in sorted(files):
            if not f.lower().endswith((".yml", ".yaml")):
                continue
            p = os.path.join(d, f)
            try:
                if _is_link(os.lstat(p)):
                    continue
                presets.append([os.path.relpath(p, profile_dir_path).replace(os.sep, "/"), file_digest(p)])
            except OSError:
                presets.append([os.path.relpath(p, profile_dir_path).replace(os.sep, "/"), "UNREADABLE"])
    if presets:
        out["presets"] = digest(sorted(presets))
    if manifest:
        out["manifest"] = digest(sorted(manifest.items()))
    return out


def fidelity_allow_digest():
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fidelity_allow.yml")
    try:
        return file_digest(p)
    except OSError:
        return None


def suite_digest(tdir, grader_cmd=None):
    """审计 RT-03：题集摘要 = sorted(task_id, task_sha)（含题面/判分器/workspace 或外部 inputs 全部输入文件）。"""
    import external_suite
    tasks = external_suite.load_tasks_from_dir(tdir, split="all", grader_cmd=grader_cmd)
    rows = []
    for t in sorted(tasks, key=lambda x: str(x.get("task_id"))):
        td = t.get("_task_dir") or os.path.join(tdir, str(t.get("task_id")))
        rows.append([str(t.get("task_id")), external_suite.task_fingerprint(t, td)])
    return digest(rows)


def plan_stamp(cfg, tids):
    """记录作答前的完整设计，不把 --only 补题子集、文件路径或凭据写入计划。"""
    ids = sorted(set(tids))
    stop = cfg.get("final_stage")
    arms = cfg.get("arms") or {}
    schedule = {}
    for name in ("stage1", "stage2"):
        stage = (cfg.get("stages") or {}).get(name)
        if stage:
            for arm in stage.get("arms", arms):
                if arm in arms and arms[arm].get("enabled", True):
                    schedule.setdefault(arm, []).append([name, stage.get("rep_from"), stage.get("rep_to")])
        if name == stop:
            break
    return {
        "schema": 1, "n_items": len(ids), "items_digest": digest(ids), "final_stage": stop,
        "base": cfg.get("base_arm") or "std", "schedule": schedule, "margin": float(cfg.get("margin", 5)),
        "model": cfg.get("model") or isolation.provider_spec(cfg)["default_model"],
        "model_version_expected": cfg.get("model_version_expected") or None,
    }


def matches_baseline(stamp, plan, arm):
    """冻结后可更换候选臂，但不能改变基准、题单、界限或该对照的遍次。"""
    if not isinstance(stamp, dict) or not isinstance(stamp.get("schedule"), dict):
        return False
    return (digest(dict(stamp, schedule=None)) == digest(dict(plan, schedule=None))
            and digest(stamp["schedule"].get(plan["base"])) == digest(plan["schedule"].get(arm)))


def condition_values(row, key):
    for src in (row, row.get("experiment"), row.get("run_conditions"), row.get("concurrency")):
        if isinstance(src, dict) and src.get(key) not in (None, ""):
            yield src[key]
    yield from row.get("concurrency_conflicts", {}).get(key, ())


def execution_conflicts(records, experiment_id_, cfg, slot_counts, configured_shards):
    """Return changed runtime conditions on a resume of the same experiment.

    The experiment ID freezes model/plugin inputs, not concurrency.  That is useful for
    adding a new arm, but silently changing the execution conditions inside one formal
    experiment makes wall/tool-time metrics incomparable.  Existing ledgers already
    record these values, so refuse before dispatch without requiring a new ledger
    schema.  Missing fields (legacy records) are unknown, not evidence of a mismatch.
    """
    want = {"max_parallel": max(1, int(cfg.get("max_parallel", 4))), "slot_shards": configured_shards}
    out = []
    for rec in records:
        if experiment_id(rec) != experiment_id_:
            continue
        arm = rec.get("arm")
        expected = dict(want)
        if arm in slot_counts:
            expected["slots_per_arm"] = slot_counts[arm]
        for key, value in expected.items():
            for got in condition_values(rec, key):
                if str(got) == str(value):
                    continue
                note = ""
                if key == "slot_shards" and "active_shards" not in rec:
                    note = "（旧记录可能只保存实际活跃分片数，无法确认配置，请核实原配置，勿据此调整并发）"
                out.append(f"{arm or '?'}: {key} 原为 {got!r}，本次为 {value!r}{note}")
    return sorted(set(out))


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
        "fidelity_allow": fidelity_allow_digest(),  # 审计 RT-10：放行表内容变化也改变实验 id
    }
    if docker:
        common["docker_home_mount"] = isolation.home_mount_mode(cfg)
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
        pdir = profile_dir(cfg, dict(arm, profile=profile)) if profile else ""
        arms[name] = {
            "profile": profile,
            "preset": arm.get("preset"),
            "plugins": arm.get("plugins") or [],
            "patches": patch_digests(arm.get("patches") or []),
            "installed": {f: file_digest(os.path.join(pdir, f))
                          for f in ("package.json", "package-lock.json")
                          if pdir and os.path.isfile(os.path.join(pdir, f))},
            # 审计 RT-10：已安装插件 node_modules 实际内容 + 预设 YAML 内容，不再只摘要 manifest
            "content": profile_content_digest(pdir) if pdir else {},
        }
        if (arm.get("expect") or {}).get("headlessControl") is True:
            arms[name]["headless_control"] = True
    return {
        "id": digest([1, common, arms, list(arms) if common["stagger_arms"] else []]),
        "environment_id": digest([1, common]),
        **({"docker_home_mount": common["docker_home_mount"]} if docker else {}),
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
