#!/usr/bin/env python3
"""将 DSH 插件预设（presets/<id>.patch.yml）自动翻译为 headless 评测覆盖层 + 金丝雀 expect 片段。

为什么需要它：
  DSH 预设（preset）只在 Web/桌面端生效，headless 评测需通过 --patch 覆盖层还原同一份工具面、规则与压缩/裁剪参数。
  手工翻译极易漏行或写错参数名；本工具复用 bench/preset_fidelity.py 的同一套解析规则自动生成覆盖层，
  保证与保真门禁（preset_fidelity.py）口径一致。

用法：
  python tools/preset_to_overlay.py \
      --preset-file ../dsh-flash-presets/presets/flash-lean-ptc-v3-5.patch.yml \
      --preset flash-lean-ptc-v3-5 \
      --dsh-version 0.4.0-alpha.1 \
      --out overlays/lean-v3-5.patch.yml \
      --print-expect

  （针对 DSH 0.4.x 运行请传 --dsh-version，按版本加载 bench/fidelity_allow.yml 放行表并在 >=0.4.0-alpha.0 时保留 retainTail。）
"""
import argparse
import json
import os
import re
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "bench"))

import yaml  # noqa: E402
import preset_fidelity as pf  # noqa: E402


KNOWN_MARKERS = ("FLASH OPERATING RULES", "FLASH BALANCE RULES", "CORE RULES")


def translate_preset(prows, dsh_version=None):
    """返回 (overlay_rows, expect_dict, skipped_notes)。"""
    if dsh_version:
        policy = pf.load_policy(pf.ALLOW_FILE, dsh_version)
        web_only = policy["web_only"]
        allow_map = policy["allow"]
        factory_persona_prefix = policy["factory_persona_prefix"]
    else:
        web_only = pf.WEB_ONLY
        allow_map = pf.DEFAULT_ALLOW
        factory_persona_prefix = pf.FACTORY_PERSONA_PREFIX

    registry = pf.version_of(dsh_version) == pf.RC2
    tool_prefix = "tool-registry" if registry else "tool-executor"
    out_rows = []
    skipped = []
    is_ptc = False
    n_rules = 0
    marker = None
    must_have = {}

    for rid, pr in prows.items():
        if registry and rid in pf.REMOVED_WORKFLOWS and pr.get("disabled") is True:
            skipped.append((rid, "RC2 出厂已移除，预设显式停用"))
            continue
        if rid in web_only:
            skipped.append((rid, "web 专用插件，headless 无需挂载"))
            continue
        allow_keys = None
        allow_reason = ""
        if rid in allow_map:
            reason, keys = pf._allow_entry(allow_map[rid])
            if keys is None:
                skipped.append((rid, f"由实验控制条件管理：{reason}"))
                continue
            allow_keys = keys
            allow_reason = reason
        if rid == "persona":
            cfg = pr.get("config") or {}
            suffix = cfg.get("suffix")
            prefix = cfg.get("prefix")
            sp_cfg = {}
            if suffix is not None:
                sp_cfg["personaSuffix"] = suffix
                n_rules = len(re.findall(r"^\s*[0-9]+\. ", suffix, flags=re.M))
                for mk in KNOWN_MARKERS:
                    if mk in suffix:
                        marker = mk
                        break
            if prefix is not None and prefix.strip() != factory_persona_prefix:
                sp_cfg["personaPrefix"] = prefix
            if sp_cfg:
                out_rows.append({"id": "system-prompt", "config": sp_cfg})
            continue
        if rid == "tool-presentation":
            if pf.eff_disabled(pr.get("disabled")) is not True:
                cfg = pr.get("config") if isinstance(pr.get("config"), dict) else {}
                mode = str(cfg.get("mode") or "").lower()
                name = str(pr.get("name") or "").strip()
                if mode == "ptc" or (not mode and name == "dsh-flash-presets/hybrid"):
                    is_ptc = True
                    out_rows.append({"id": tool_prefix + "-native", "disabled": True})
                    out_rows.append({"id": tool_prefix + "-ptc", "disabled": False})
            continue
        if rid in ("tool-registry-native", "tool-registry-ptc", "tool-executor-native", "tool-executor-ptc"):
            if registry and rid.endswith("-ptc") and pf.preset_wants_ptc(prows):
                if "tool-registry-native" not in prows and "tool-executor-native" not in prows:
                    out_rows.append({"id": "tool-registry-native", "disabled": True})
                pr = dict(pr, disabled=False)
            if registry:
                rid = rid.replace("tool-executor-", "tool-registry-")
            row = {"id": rid}
            if "disabled" in pr and isinstance(pr["disabled"], bool):
                row["disabled"] = pr["disabled"]
                if rid.endswith("-ptc") and pr["disabled"] is False:
                    is_ptc = True
            if isinstance(pr.get("config"), dict) and pr["config"]:
                row["config"] = pr["config"]
            out_rows.append(row)
            continue

        dis = pr.get("disabled")
        cfg = pf.row_config(pr, dsh_version=dsh_version)
        if allow_keys and isinstance(cfg, dict):
            stripped = [k for k in cfg if k in allow_keys]
            if stripped:
                cfg = {k: v for k, v in cfg.items() if k not in allow_keys}
                skipped.append((rid, f"已忽略受控键 {', '.join(stripped)}：{allow_reason}"))
        cfg = cfg or None
        if isinstance(dis, str) and dis.startswith("JS:"):
            # 平台条件行（如 tool-bash / tool-pwsh）由 headless base 原生处理
            skipped.append((rid, f"平台条件行（{dis}），沿用 headless base"))
            continue
        if dis is None and not cfg:
            # 无参数且未停用的默认挂载行，headless base 已有默认定义
            continue
        row = {"id": rid}
        if isinstance(dis, bool):
            row["disabled"] = dis
        if cfg:
            row["config"] = cfg
        out_rows.append(row)

        # 提取关键金丝雀指纹（压缩阈值、裁切阈值、子代理开关、停用的 workflow）
        if rid == "compaction-basic" and cfg and "thresholdRatio" in cfg:
            must_have[rid] = f"thresholdRatio: {cfg['thresholdRatio']}"
        elif rid == "tool-result-pruner" and cfg and "thresholdChars" in cfg:
            must_have[rid] = f"thresholdChars: {cfg['thresholdChars']}"
        elif rid == "tool-subagent" and cfg and cfg.get("modelSelection") is True:
            must_have[rid] = "modelSelection: true"
        elif rid == "tool-workflow" and dis is True:
            must_have[rid] = "disabled: true"

    if registry and is_ptc:
        must_have["tool-registry-native"] = "disabled: true"
        must_have["tool-registry-ptc"] = "disabled: false"
    expect = {
        "rules": n_rules,
        "ptc": is_ptc,
        "mustHave": must_have,
        "toolsAny": ["run_code"] if is_ptc else ["read", "glob", "grep", "pwsh", "bash", "write", "edit"],
        "toolsNone": ["read"] if is_ptc else ["run_code"],
    }
    if marker:
        expect["marker"] = marker
    return out_rows, expect, skipped


def render_yaml(preset_id, src_label, rows, skipped):
    header = [
        f"# 自动由 tools/preset_to_overlay.py 从预设 `{preset_id}` 生成（来源：{src_label}）",
        "# 请勿手工删改关键参数；源预设更新后重新运行脚本并用 bench/preset_fidelity.py 复核。",
    ]
    if skipped:
        header.append("# 已跳过的非 headless / 受控行：")
        for rid, why in skipped:
            clean_why = " ".join(str(why).split())
            header.append(f"#   - {rid}: {clean_why}")
    body = yaml.safe_dump(rows, allow_unicode=True, sort_keys=False, width=1000)
    return "\n".join(header) + "\n\n" + body


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--preset-file", required=True, help="预设补丁 YAML 文件路径（如 presets/flash-lean-ptc-v3-5.patch.yml）")
    ap.add_argument("--preset", required=True, help="预设 id（如 flash-lean-ptc-v3-5）")
    ap.add_argument("--out", default=None, help="输出的 headless overlay YAML 路径（不传则打印到 stdout）")
    ap.add_argument("--dsh-version", default=None, help="目标 DSH 版本（例如 0.4.0-alpha.1；>=0.4.0-alpha.0 时保留 retainTail）")
    ap.add_argument("--print-expect", action="store_true", help="同时打印可直接粘贴进 config.json 的 expect 片段")
    a = ap.parse_args()

    prows = pf.preset_rows(a.preset, "", a.preset_file)
    try:
        rows, expect, skipped = translate_preset(prows, dsh_version=a.dsh_version)
        if pf.version_of(a.dsh_version) == pf.RC2 and a.preset == pf.FLASH_LEAN:
            bundle = pf.flash_bundle(a.preset_file)
            if pf.prefer_fl_bash(bundle):
                # headless 缺少 composedPreset，显式还原 Windows 的互斥 Shell。
                rows.append({"id": "tool-pwsh", "disabled": True})
                expect["mustHave"]["fl-bash"] = bundle["fl-bash"]["name"]
                expect["mustHave"]["tool-pwsh"] = "disabled: true"
                expect["ptcShell"] = "fl_bash"
    except (pf.PolicyError, OSError, ValueError, yaml.YAMLError) as ex:
        print(f"预设转换失败：{ex}", file=sys.stderr)
        return 2
    text = render_yaml(a.preset, os.path.basename(a.preset_file), rows, skipped)

    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"✔ 已生成覆盖层：{a.out}（{len(rows)} 行，跳过 {len(skipped)} 行）")
    else:
        print(text)

    if a.print_expect:
        print("\n# 可直接贴入 config.json -> arms.<你的臂名>.expect：")
        print(json.dumps(expect, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
