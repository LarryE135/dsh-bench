#!/usr/bin/env python3
"""预设保真检查：某臂声称对齐的 agent preset，与它实际合成出来的 headless 配置逐行比对。

为什么需要它：预设（preset）只有 Web/桌面端能选中，headless 跑的是覆盖层翻译版本。翻译一旦漏行
（例如 std 臂漏了 tool-subagent 的 modelSelection/modelDiscovery，或 ptc 臂漏了停用 tool-workflow），
配置看起来一切正常、金丝雀也全绿，但那一臂已经不是它自称的配置了。这个脚本把"自称"和"实际"钉在一起。

怎么比：
  1. 取预设定义：优先用现网 profile 的 dump（默认 --profile web，因为它同时含 preset-standard/ptc/minimal/
     cordis 与四个 flash 预设；desktop profile 实测 dump 失败），也支持直接给 --preset-file。
  2. 取实际配置：该臂 --dump-config 的合成结果（setup 会写 runs/_setup/<臂>.dump.txt）。
  3. 逐行分类：
       aligned            —— 预设行与合成配置一致
       translated         —— 预设行的等价表达（persona → system-prompt，tool-presentation → 执行器开关）
       absent-in-headless —— 预设里有、headless base 没有（web 专用插件），只能记录
       allowed            —— 已知且写明理由的差异（见 bench/fidelity_allow.yml：allow 逐键/整行放行，
                             absent_allow 单独放行“整行缺席”，按 DSH 版本分节，找不到对应节就拒绝判定）
       mismatch           —— 存在、不同、且没人管：**非零退出**，禁止开跑

用法：
  python preset_fidelity.py --arm std --preset standard --dump ../runs/_setup/std.dump.txt
  python preset_fidelity.py --arm v3-5 --preset flash-lean-ptc-v3-5 --preset-file <presets/flash-lean-ptc-v3-5.patch.yml> --dump ...
"""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)

import yaml  # noqa: E402


class L(yaml.SafeLoader):
    pass


L.add_constructor("tag:yaml.org,2002:js", lambda loader, node: "JS:" + loader.construct_scalar(node))

# DSH 0.4 的 headless 基础配置将工具入口从 executor 改名为 registry。
EXECUTORS = ("tool-executor-native", "tool-executor-ptc")
REGISTRIES = ("tool-registry-native", "tool-registry-ptc")
TOOL_ROWS = EXECUTORS + REGISTRIES
RULE_MARKERS = ("FLASH OPERATING RULES", "FLASH BALANCE RULES", "CORE RULES")

FLASH_PACKAGE = "dsh-flash-presets"
FLASH_VERSION = "0.4.6-alpha2"
RC2 = "0.4.0-rc.2"
RC2_FLASH_VERSION = "0.4.6-alpha1"
RC2_FLASH_PATCH_SHA256 = "37216eec8d37b7a7e8c848e9369e352ac69224e63934c04f550bfefac5c51598"
REMOVED_WORKFLOWS = ("workflow-ptc", "tool-workflow")
FLASH_PRESETS = ("flash-lean-ptc-v3-5", "flash-lean-ptc-v3-5-balance")
# Reviewed cordis.patch.yml from the published alpha2 package, UTF-8 with LF.
# A new bundle needs a review of its insertions and changes to host rows.
FLASH_PATCH_SHA256 = "c0bf4a70f47828f90b3b4b99317c2542702d4690c912db82b7daa0d886fb03bb"
# 本地修复版只改变两个设置读取表达式。已发布的 npm 版本仍严格匹配原件。
FLASH_BOM_PATCH_SHA256 = "4d8066eedad2edfa6919aa9cd9ae90b191593ee94f859d57a3e6c6140fee87d9"

# 预设行 → headless 里的等价表达（不按同名行比）
EQUIV = {
    "persona": "system-prompt.personaSuffix / personaPrefix",
    "tool-presentation": "原生 / PTC 工具面开关",
    **{rid: "原生 / PTC 工具面开关" for rid in TOOL_ROWS},
}

# 审计 RT-06：双向比对时，合成配置里允许出现但预设不会显式列出的行。
# 1) EQUIV 的落地行：system-prompt 由 persona 翻译而来；tool-executor-*/tool-presentation 由工具面等价翻译而来。
EQUIV_DUMP_ROWS = {"system-prompt", *TOOL_ROWS, "tool-presentation"}
# 2) runner 路由/持久化层必然注入的 headless 基础行（这些行不是预设的一部分，启用不算漂移）。
#    每项都必须写明理由；新增条目要随 DSH 版本复核（放行表直到到期仍受上面的 until 约束）。
BASE_DUMP_ROWS = {
    "llm-deepseek": "runner 路由层：官方 DeepSeek 适配器指向记账代理",
    "llm-pi-ai": "runner 路由层：OpenAI/Anthropic 兼容适配器指向记账代理",
    "agent-default-model": "runner 路由层：固定 provider/model/reasoningEffort",
    "session-persistence-jsonl": "runner 路由层：会话日志写到本次运行专属目录",
    "storage-json": "runner 路由层：存储写到本次运行专属目录",
}

# 放行表外置到按 DSH 版本分节的数据文件（审计 R-20，下游#8）；见 bench/fidelity_allow.yml 开头的说明
ALLOW_FILE = os.path.join(HERE, "fidelity_allow.yml")
_VER_RX = re.compile(r"\b(\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?)\b")


class PolicyError(Exception):
    pass


_SEMVER_RX = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z][0-9A-Za-z.-]*))?$")


def semver_key(v):
    """把 X.Y.Z[-pre] 转成可比较的 key（semver：预发布 < 正式；数字段按数值比较）。非法返回 None。"""
    m = _SEMVER_RX.match(str(v or "").strip())
    if not m:
        return None
    pre = m.group(4)
    if pre is None:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 1, ())
    parts = []
    for p in pre.split("."):
        parts.append((0, int(p)) if p.isdigit() else (1, p))
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, tuple(parts))


def version_of(text):
    m = _VER_RX.search(str(text or ""))
    return m.group(1) if m else None


def load_policy(path=ALLOW_FILE, dsh_version=None, latest=False):
    """按 DSH 版本选一节放行表。找不到对应节、某条放行没写理由、或 until 缺失/非法/已到期 → PolicyError（fail-closed）。

    审计 RT-06/MT-F4：`until` 是复核版本上限（DSH 版本命名空间，exclusive）。每条 allow/absent_allow 必须同时有非空
    reason 与合法 until；当前 DSH 版本 >= until 即到期（必须复核后更新/删除）。"""
    import fnmatch
    try:
        doc = yaml.safe_load(open(path, encoding="utf-8"))
    except (OSError, yaml.YAMLError) as ex:
        raise PolicyError(f"读不了放行表 {path}：{ex}")
    sections = (doc or {}).get("sections") or []
    if not sections:
        raise PolicyError(f"放行表 {path} 里没有任何 sections")
    ver = version_of(dsh_version) if dsh_version else None
    if latest:
        sec = sections[-1]
    else:
        if not ver:
            raise PolicyError(f"认不出 DSH 版本（{dsh_version!r}），无法选放行表的节：拒绝判定")
        sec = next((x for x in sections if any(fnmatch.fnmatchcase(ver, pat) for pat in (x.get("versions") or []))), None)
        if sec is None:
            raise PolicyError(f"放行表 {os.path.basename(path)} 没有 DSH {ver} 的节（已有："
                              + "；".join(",".join(x.get("versions") or []) for x in sections)
                              + "）。新版本的差异要有人复核、写好理由后加一节再放行")
    for table in ("allow", "absent_allow"):
        for rid, ent in (sec.get(table) or {}).items():
            if not isinstance(ent, dict) or not str(ent.get("reason") or "").strip():
                raise PolicyError(f"放行表 {sec.get('id')} 的 {table}.{rid} 没写理由（reason）")
            until_raw = ent.get("until")
            until = str(until_raw).strip() if isinstance(until_raw, str) else ""
            ukey = semver_key(until)
            if not until or ukey is None:
                raise PolicyError(f"放行表 {sec.get('id')} 的 {table}.{rid} 没写合法的复核版本上限 until（需要 X.Y.Z，例如 0.3.0；当前={until_raw!r}）")
            if ver:
                vkey = semver_key(ver)
                if vkey is not None and vkey >= ukey:
                    raise PolicyError(f"放行表 {sec.get('id')} 的 {table}.{rid} 已到期（until={until}，当前 DSH {ver}）：必须复核后更新 until 或删除该条放行")
    return {"id": sec.get("id"), "allow": dict(sec.get("allow") or {}), "absent_allow": dict(sec.get("absent_allow") or {}),
            "web_only": set(sec.get("web_only") or []),
            "factory_persona_prefix": sec.get("factory_persona_prefix") or "You are a coding agent powered by the {{model}} model."}


_DEFAULT = load_policy(latest=True)
# 兼容旧接口：最后一节（当前支持的最新 DSH）的放行表
DEFAULT_ALLOW = _DEFAULT["allow"]
ABSENT_ALLOW = _DEFAULT["absent_allow"]
WEB_ONLY = _DEFAULT["web_only"]
FACTORY_PERSONA_PREFIX = _DEFAULT["factory_persona_prefix"]


def _allow_entry(v):
    """放行条目 → (理由, 允许的键集合或 None=整行)。兼容旧的 {行: "理由"} 写法。"""
    if isinstance(v, dict):
        keys = v.get("keys")
        return str(v.get("reason") or ""), (set(keys) if keys else None)
    return str(v), None


def split_rows(text, *, unique=()):
    """按列 0 的 "- id: " 切顶层行（注意：不能 strip 后再判，否则把缩进的子行也切了）。"""
    out, cur, buf = {}, None, []
    for ln in text.splitlines():
        m = re.match(r"^- id: (\S+)$", ln)
        if m or ln.strip().startswith("--- stderr"):
            if cur is not None:
                # parse_entry 会用换行拼回文本。下一行已开始，故前一块末尾确有换行。
                out[cur] = buf + [""] if buf else []
            if not m:
                return out
            cur, buf = m.group(1), []
            if cur in unique and cur in out:
                raise ValueError(f"合成配置中 {cur} 出现多次，无法确定生效行")
        elif cur is not None:
            buf.append(ln)
    if cur is not None:
        out[cur] = buf + [""] if buf and text.endswith(("\n", "\r")) else buf
    return out


def parse_entry(lines):
    try:
        doc = yaml.load("- id: X\n" + "\n".join(lines), Loader=L)
        return doc[0] if isinstance(doc, list) and doc else {}
    except Exception as ex:  # 解析不了就当成空行，交给上层报 mismatch
        return {"__parse_error__": str(ex)[:120]}


def rule_numbers(suffix):
    return re.findall(r"^[ \t]*([0-9]+)\. ", suffix, flags=re.M)


def active_persona(rows):
    """只读取当前 system-prompt。已注册的其他预设也包含完整规则文本。"""
    if "system-prompt" not in rows:
        return ""
    row = parse_entry(rows["system-prompt"])
    if "__parse_error__" in row or row.get("disabled", False) is not False:
        raise ValueError("system-prompt 未启用或无法解析")
    config = row.get("config", {})
    if not isinstance(config, dict) or not isinstance(config.get("personaSuffix", ""), str):
        raise ValueError("system-prompt.config.personaSuffix 必须是文本")
    return config.get("personaSuffix", "")


def common_disabled_tools(cfg):
    """按公共覆盖层的顺序读取显式工具开关，不把某个模板的约束强加给其它实验。"""
    import isolation
    switches = {}
    for text in isolation.patch_texts(cfg.get("common_patches") or []):
        try:
            rows = yaml.load(text, Loader=L) or []
        except yaml.YAMLError as ex:
            raise ValueError(f"无法解析公共覆盖层：{ex}") from ex
        for row in rows:
            if isinstance(row, dict) and str(row.get("id")).startswith("tool-") and "disabled" in row:
                switches[row["id"]] = row["disabled"]
    return {rid for rid, disabled in switches.items() if disabled is True}


def eff_disabled(v, is_win=None):
    """预设里没写 disabled = 挂载（False）；写了 !!js 就按当前宿主平台（win32 与否）求值。
    审计 R-09：认不出的 !!js 表达式不再一律当“未停用”（两边可能同样被误判而互相掩盖），
    返回 ("?", 表达式)，比较时只有两边是同一个表达式才算一致。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, str) and v.startswith("JS:"):
        win = (os.name == "nt") if is_win is None else bool(is_win)
        expr = v[3:].strip()
        if re.fullmatch(r"process\.platform\s*===?\s*['\"]win32['\"]", expr):
            return win
        if re.fullmatch(r"process\.platform\s*!==?\s*['\"]win32['\"]", expr):
            return not win
        return ("?", expr)
    return False


def flat(items):
    for it in items:
        if it.get("name") == "cordis:group" and isinstance(it.get("config"), list):
            yield from flat(it["config"])
        else:
            yield it


def tool_pair(dsh_version):
    version = semver_key(version_of(dsh_version))
    return REGISTRIES if version and version[:3] >= (0, 4, 0) else EXECUTORS


def omits_default_prefix(dsh_version):
    """只有旧版允许省略默认前缀。0.4 的 system-prompt.config 整块替换，缺键就是没有前缀。"""
    version = semver_key(version_of(dsh_version))
    return version is not None and version[:2] < (0, 4)


def ptc_on(dump_text):
    rows = split_rows(dump_text, unique=REGISTRIES)
    for native, ptc in (REGISTRIES, EXECUTORS):
        if native in rows or ptc in rows:
            if not (native in rows and ptc in rows):
                return False
            left, right = parse_entry(rows[native]), parse_entry(rows[ptc])
            # 单独的覆盖层只有开关。真实导出同时给出两个模块名。
            if native in REGISTRIES and ("name" in left or "name" in right):
                if any(entry.get("name") != "@deepseek-ai/dsh-" + rid
                       for rid, entry in ((native, left), (ptc, right))):
                    return False
            return left.get("disabled") is True and right.get("disabled") is False
    if "tool-presentation" in rows:
        return preset_wants_ptc({"tool-presentation": parse_entry(rows["tool-presentation"])})
    return False


def cache_path(path, dsh_version, launcher=None):
    """审计 R-09：预设 dump 诊断副本按 DSH 版本和启动器命名，版本不明时不留副本。"""
    ver = version_of(dsh_version)
    if not ver:
        return None
    import hashlib
    key = hashlib.sha256(json.dumps([str(dsh_version).strip(), launcher or []]).encode("utf-8")).hexdigest()[:12]
    root, ext = os.path.splitext(path)
    return f"{root}.{ver}.{key}{ext or '.txt'}"


def presets_dump(cfg, path, dsh_version=None):
    """每次重新取得预设定义。带版本的文件只留作诊断，不能作为保真判据复用。"""
    import isolation, leakcheck, run_bench
    launcher = run_bench.resolve_dsh(cfg)
    cpath = cache_path(path, dsh_version, launcher) if path else None
    cmd = launcher + ["--profile", "web", "--dump-config"]
    home = isolation.dsh_home(cfg, cfg.get("isolation") == "docker")
    env = isolation.clean_env(cfg, home, leakcheck.RX)
    env["DSH_HOME"] = home
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=300)
    if p.returncode != 0 or len(p.stdout or "") < 1000:
        raise SystemExit("拿不到预设来源 dump（--profile web --dump-config 失败）：" + (p.stderr or "")[:300])
    if cpath:
        directory = os.path.dirname(os.path.abspath(cpath))
        os.makedirs(directory, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(p.stdout)
            os.replace(tmp, cpath)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
    return p.stdout


def live_preset_digest(cfg, arms=None):
    """绑定本次启用臂的实际预设定义与同版出厂 headless 配置（优先级与 preset_rows 一致）。"""
    import provenance
    if cfg.get("isolation") == "docker":
        return None
    arm_map = cfg.get("arms") or {}
    names = sorted(arms) if arms is not None else sorted(arm_map)
    targets = [(arm, arm_map[arm].get("preset")) for arm in names if isinstance(arm_map.get(arm), dict) and arm_map[arm].get("preset")]
    if not targets:
        return None
    web_rows = split_rows(presets_dump(cfg, None))
    items = []
    for arm, preset in targets:
        key = "preset-" + preset
        if key in web_rows and not uses_flash_bundle(arm_map[arm]):
            items.append([arm, preset, "builtin", provenance.digest(web_rows[key])])
            continue
        pf = find_preset_file(preset, cfg, arm)
        if not pf:
            raise SystemExit(f"找不到预设 {preset}：既不在 --profile web --dump-config 里，也没在 profile 的 node_modules 里")
        items.append([arm, preset, "file", provenance.file_digest(pf)])
    all_presets = sorted((k, v) for k, v in web_rows.items() if k.startswith("preset-"))
    items.append(["*", "builtin_presets", provenance.digest(all_presets)])
    factory = factory_headless_rows(cfg)
    items.append(["*", "factory_headless", provenance.digest(
        sorted((k, json.dumps(v, sort_keys=True)) for k, v in factory.items())
    )])
    return provenance.digest(items)


def factory_headless_rows(cfg):
    """读取同一 CLI 在独立目录生成的出厂配置，不安装实验插件，不加载实验覆盖层。"""
    import isolation, leakcheck, run_bench
    cmd = run_bench.resolve_dsh(cfg) + ["--profile", "clean", "--from-default-profile", "headless", "--dump-config"]
    with tempfile.TemporaryDirectory(prefix="wh-") as home:
        env = isolation.clean_env(cfg, home, leakcheck.RX)
        env["DSH_HOME"] = home
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120)
        except (OSError, subprocess.SubprocessError) as ex:
            raise ValueError(f"无法读取出厂 headless 配置：{ex}") from ex
    rows = {rid: parse_entry(lines) for rid, lines in split_rows(p.stdout, unique=REGISTRIES).items()}
    if p.returncode or len(rows) < 5 or any("__parse_error__" in row for row in rows.values()):
        raise ValueError(f"出厂 headless 配置不可用（退出码 {p.returncode}，{len(rows)} 行）")
    return rows


def find_preset_file(preset_id, cfg=None, arm=None):
    """flash 预设由 dsh-flash-presets 插件随包提供，不在 web profile 的 dump 里（dump 只有 4 个内置预设）。
    审计 R-09：只在**这一臂自己的 profile** 的 node_modules 下找（cfg.dsh_home + 该臂 profile），
    不再写死 ~/.dsh 与 ~/.local/share/wh、也不取第一个 glob 命中——那可能拿别的 profile 里另一版插件的预设来比。
    同一 profile 里找到多份同名预设 → 拒绝判定。"""
    import leakcheck
    if not cfg or not arm:
        return None
    import isolation
    try:
        prof = isolation.profile_of(cfg, arm)
    except (SystemExit, KeyError):
        return None
    base = os.path.join(isolation.dsh_home(cfg, cfg.get("isolation") == "docker"), "profiles", prof, "node_modules")
    # 审计 RT-02：不用递归 glob（会跟随目录链接）；安全遍历，不跟随链接/junction、realpath 校验、带上限
    hits = []
    target = preset_id + ".patch.yml"
    if os.path.isdir(base) and not leakcheck.is_link_like(base):
        for d, _dirs, files in leakcheck.safe_walk(base):
            if os.path.basename(d) == "presets" and target in files:
                p = os.path.join(d, target)
                if not leakcheck.is_link_like(p):
                    hits.append(p)
    hits = sorted(set(hits))
    if len(hits) > 1:
        raise SystemExit(f"profile {prof} 里有 {len(hits)} 份 {preset_id}.patch.yml，无法确定用哪一份：" + "；".join(hits[:3]))
    return hits[0] if hits else None


def flash_bundle_pins(arm):
    """按明确声明的包版本锁定注册补丁。本地归档另由安装后的元数据识别版本。"""
    plugins = arm.get("plugins") or []
    if (arm.get("preset") not in FLASH_PRESETS or not isinstance(plugins, list)
            or len(plugins) != 1 or not isinstance(plugins[0], str)):
        return {}
    pins = {FLASH_VERSION: list(flash_patch_digests(arm)), RC2_FLASH_VERSION: [RC2_FLASH_PATCH_SHA256]}
    if plugins[0].lower().endswith(".tgz"):
        return pins
    return {v: sha for v, sha in pins.items() if plugins[0] == f"{FLASH_PACKAGE}@{v}"}


def uses_flash_bundle(arm):
    return bool(flash_bundle_pins(arm))


def _same_config(a, b):
    # In Python, True == 1. YAML distinguishes these settings.
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def flash_patch_digests(spec):
    if spec["plugins"][0].lower().endswith(".tgz"):
        return (FLASH_PATCH_SHA256, FLASH_BOM_PATCH_SHA256)
    return (FLASH_PATCH_SHA256,)


def flash_bundle_rows(cfg, arm, version):
    """Read the reviewed bundle as YAML data. Never derive expected rows from the candidate dump."""
    import isolation
    spec = cfg["arms"][arm]
    if not uses_flash_bundle(spec) or version_of(version) not in ("0.4.0-rc.2", "0.4.1-alpha.2"):
        raise ValueError("Flash 组合包需要已核实的插件、预设和 DSH 版本")
    profile = Path(isolation.dsh_home(cfg)) / "profiles" / isolation.profile_of(cfg, arm)
    selected = spec["preset"]
    source = find_preset_file(selected, cfg, arm)
    if not source:
        raise ValueError(f"当前 profile 未安装 {selected}")
    manifest = json.loads(_read_bundle_file(profile / "package.json"))
    bundles = _bundle_object(manifest, "dsh", "profile").get("bundles")
    dependency = _bundle_object(manifest, "dependencies").get(FLASH_PACKAGE)
    if (not isinstance(bundles, list) or bundles.count(FLASH_PACKAGE) != 1
            or not isinstance(dependency, str) or not dependency):
        raise ValueError("当前 profile 没有唯一注册 dsh-flash-presets")
    return flash_package_rows(source, selected, flash_bundle_pins(spec), version)


def _read_bundle_file(path):
    import leakcheck
    if leakcheck.is_link_like(str(path)):
        raise ValueError(f"组合包元数据不能是链接：{path.name}")
    return path.read_text(encoding="utf-8")


def _bundle_object(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data if isinstance(data, dict) else {}


def flash_package_rows(source, selected, pins, host):
    """转换与实装验收共用一份声明，逐项保留插件和宿主覆盖行。"""
    package = Path(source).absolute().parents[1]
    meta = _bundle_object(json.loads(_read_bundle_file(package / "package.json")))
    version = meta.get("version")
    if (meta.get("name") != FLASH_PACKAGE or not isinstance(version, str) or version not in pins
            or _bundle_object(meta, "dsh", "bundle").get("patch") != "cordis.patch.yml"):
        raise ValueError("Flash 组合包与声明的插件或版本不一致")
    if version == RC2_FLASH_VERSION and (version_of(host) != RC2 or selected != FLASH_PRESETS[0]):
        raise ValueError("Flash alpha1 组合包仅复核了 DSH 0.4.0-rc.2 上的 Lean v3.5")
    patch = _read_bundle_file(package / "cordis.patch.yml")
    if hashlib.sha256(patch.encode("utf-8")).hexdigest() not in pins[version]:
        raise ValueError("Flash 组合包补丁与已核实版本不一致")
    expected = {}
    for block in yaml.load(patch, Loader=L):
        if "insert" in block:
            for row in block["insert"]:
                expected[row["id"]] = row
        else:
            # The three existing host rows have no other settings on either audited host.
            rid = block["id"]
            expected[rid] = {"name": "@deepseek-ai/dsh-" + rid, **block}
    expected["session-log-deepseek"]["config"] = {"enabled": False}  # common.patch.yml
    preset = yaml.load(_read_bundle_file(Path(source)), Loader=L)
    if not _same_config(preset, [{"insert": [expected["preset-" + selected]]}]):
        raise ValueError(f"组合包注册行与 {selected} 预设文件不一致")
    return expected


def preset_rows(preset_id, presets_text, preset_file, cfg=None, arm=None):
    if not preset_file and presets_text and ("preset-" + preset_id) not in split_rows(presets_text):
        preset_file = find_preset_file(preset_id, cfg, arm)   # flash 预设：回落到这一臂 profile 里插件自带的预设文件
        if not preset_file:
            raise SystemExit(f"找不到预设 {preset_id}：既不在 profile dump 里，也没在 node_modules 下找到 presets/{preset_id}.patch.yml")
    if preset_file:
        doc = yaml.load(open(preset_file, encoding="utf-8"), Loader=L)
        cfg = next(x for blk in doc for x in blk.get("insert", []) if x.get("config", {}).get("id") == preset_id)["config"]
        return {r["id"]: r for r in flat(cfg["plugins"])}
    rows = split_rows(presets_text)
    key = "preset-" + preset_id
    if key not in rows:
        raise SystemExit(f"预设来源里没有 {key}（可用：" + ", ".join(k for k in rows if k.startswith("preset-")) + "）")
    cfg = parse_entry(rows[key]).get("config", {})
    return {r["id"]: r for r in flat(cfg.get("plugins", []))}


def preset_wants_ptc(prows):
    """审计 R-09：按预设自己声明的工具面求期望值（原来只要预设里有 tool-presentation/tool-executor-* 任意一行就要求 PTC，
    非 PTC 预设会被误判 mismatch）。支持 dsh-flash-presets/hybrid（无桌面工具的 headless 场景退回纯 PTC）。"""
    tp = prows.get("tool-presentation")
    if tp is not None and eff_disabled(tp.get("disabled")) is not True:
        mode = ((tp.get("config") or {}) if isinstance(tp.get("config"), dict) else {}).get("mode")
        if mode is not None:
            return str(mode).lower() == "ptc"
        if str(tp.get("name") or "").strip() in ("dsh-flash-presets/hybrid", "@deepseek-ai/dsh-tool-registry-ptc"):
            return True
    for native, ptc in (REGISTRIES, EXECUTORS):
        if native in prows or ptc in prows:
            return (ptc in prows and eff_disabled(prows[ptc].get("disabled")) is False
                    and (native not in prows or eff_disabled(prows[native].get("disabled")) is True))
    return False


_RETAIN_TAIL_MIN_VER = semver_key("0.4.0-alpha.0")
_QUOTE_TOKENS_MIN_VER = semver_key("0.4.0-rc.2")
FLASH_COMPACTION = os.path.join(HERE, "flash_compaction.json")

_JS_COMPACTION_RATIO_RX = re.compile(
    r"thresholdRatio:\s*\(\(\)=>\{(?:(?!\}\)\(\)).)*?return\s+ur===ur\?ur:(\d+(?:\.\d+)?)\s*;?\s*\}\)\(\)",
    re.S,
)
_JS_COMPACTION_RETAIN_RX = re.compile(
    r"retainTokens:\s*\(\(\)=>\{(?:(?!\}\)\(\)).)*?return\s+ur===ur\?ur:(\d+)\s*;?\s*\}\)\(\)",
    re.S,
)
_JS_COMPACTION_AUTO_RX = re.compile(
    r"auto:\s*\(\(\)=>\{(?:(?!\}\)\(\)).)*?return\s+(true|false)\s*;?\s*\}\)\(\)",
    re.S,
)
_JS_COMPACTION_RETAIN_TAIL_RX = re.compile(
    r"if\s*\([^)]*Config\?\.dict\?\.retainTail[^)]*\)\s*o\.retainTail\s*=\s*u\?\.retainTail\s*(!==?\s*false|===?\s*true)",
    re.S,
)

# 0.4.0–0.4.4 逐键 !!js 写法（compaction-basic.config.{thresholdRatio,retainTokens,auto}）
_JS_KEY_RATIO_RX = re.compile(r"return\s+ur===ur\?ur:(\d+(?:\.\d+)?)\s*;?\s*\}\s*\)\s*\([^)]*\)\s*$", re.S)
_JS_KEY_RETAIN_RX = re.compile(r"return\s+ur===ur\?ur:(\d+)\s*;?\s*\}\s*\)\s*\([^)]*\)\s*$", re.S)
_JS_KEY_AUTO_RX = re.compile(r"return\s+(true|false)\s*;?\s*\}\s*\)\s*\([^)]*\)\s*$", re.S)


def _dsh_supports_retain_tail(dsh_version):
    """DSH 0.4.0-alpha.0+ 支持 compaction-basic.retainTail。未传或无法识别版本返回 None。"""
    if not dsh_version:
        return None
    ver = version_of(dsh_version) or str(dsh_version).strip()
    vkey = semver_key(ver)
    if vkey is None:
        return None
    return vkey >= _RETAIN_TAIL_MIN_VER


def _flash_compaction(expr, dsh_version, observed):
    """按整段表达式匹配 Flash 导出的默认值，不执行 !!js，也不推断未知策略。"""
    signature = hashlib.sha256(expr[3:].strip().encode("utf-8")).hexdigest()
    with open(FLASH_COMPACTION, encoding="utf-8") as f:
        policies = json.load(f)
    policy = next((p for p in policies.values()
                   if signature in (p["expressionSha256"], p.get("bomExpressionSha256"))), None)
    if policy is None:
        return None
    version = semver_key(version_of(dsh_version))
    # 旧接口未指定版本时，只有比对现成 dump 才能从键的存在推断宿主能力。
    quotes = version >= _QUOTE_TOKENS_MIN_VER if version else "quoteTokens" in observed
    tail = version >= _RETAIN_TAIL_MIN_VER if version else "retainTail" in observed
    fields = policy["quotes"] if quotes else policy["tail"] if tail else {}
    return {**policy["defaults"], **fields}


def _parse_compaction_js_defaults(expr, dsh_version=None, observed=()):
    """静态提取 dsh-flash-presets 0.4.5+ compaction-basic 标量 !!js 表达式的默认常量（不执行 JS）。"""
    if not isinstance(expr, str) or not expr.startswith("JS:"):
        return None
    if "quoteTokens" in expr:
        return _flash_compaction(expr, dsh_version, observed)
    m_ratio = _JS_COMPACTION_RATIO_RX.search(expr)
    m_retain = _JS_COMPACTION_RETAIN_RX.search(expr)
    m_auto = _JS_COMPACTION_AUTO_RX.search(expr)
    if not (m_ratio and m_retain and m_auto):
        return None
    ratio = float(m_ratio.group(1))
    retain = int(m_retain.group(1))
    if not (0 < ratio <= 1) or retain < 0:
        return None
    out = {
        "thresholdRatio": ratio,
        "retainTokens": retain,
        "auto": m_auto.group(1) == "true",
    }
    m_rt = _JS_COMPACTION_RETAIN_TAIL_RX.search(expr)
    tail = _dsh_supports_retain_tail(dsh_version)
    if m_rt and (tail or (tail is None and "retainTail" in observed)):
        out["retainTail"] = m_rt.group(1).startswith("!")
    return out


def _parse_compaction_js_dict(cfg):
    """静态提取 dsh-flash-presets 0.4.0–0.4.4 逐键 !!js 写法的默认常量；任意未知或无法解析的 JS 值 fail-closed 抛 ValueError。"""
    out = {}
    for k, v in cfg.items():
        if not (isinstance(v, str) and v.startswith("JS:")):
            out[k] = v
            continue
        if k == "thresholdRatio":
            m = _JS_KEY_RATIO_RX.search(v)
            val = float(m.group(1)) if m else None
            if val is None or not (0 < val <= 1):
                raise ValueError(f"无法静态解析 compaction-basic.config.{k} 的 !!js 表达式：{v[:120]!r}")
            out[k] = val
        elif k == "retainTokens":
            m = _JS_KEY_RETAIN_RX.search(v)
            val = int(m.group(1)) if m else None
            if val is None or val < 0:
                raise ValueError(f"无法静态解析 compaction-basic.config.{k} 的 !!js 表达式：{v[:120]!r}")
            out[k] = val
        elif k == "auto":
            m = _JS_KEY_AUTO_RX.search(v)
            if not m:
                raise ValueError(f"无法静态解析 compaction-basic.config.{k} 的 !!js 表达式：{v[:120]!r}")
            out[k] = m.group(1) == "true"
        else:
            raise ValueError(f"无法静态解析 compaction-basic.config.{k} 的未知 !!js 字段：{v[:120]!r}")
    return out


def row_config(r, dsh_version=None, *, observed=()):
    c = r.get("config")
    rid = r.get("id")
    if isinstance(c, dict):
        if rid == "compaction-basic" and any(isinstance(v, str) and v.startswith("JS:") for v in c.values()):
            return _parse_compaction_js_dict(c)
        return c
    if rid == "compaction-basic" and isinstance(c, str) and c.startswith("JS:"):
        parsed = _parse_compaction_js_defaults(c, dsh_version=dsh_version, observed=observed)
        if parsed is None:
            raise ValueError(f"无法静态解析 compaction-basic.config 的 !!js 表达式：{c[:120]!r}")
        return parsed
    return {}


_row_cfg = row_config


def config_diffs(pc, hc):
    """双向比较 config（审计 R-09）：预设写了的键要一致，合成配置里多出来的键也要报。返回 [(键, 说明)]。"""
    diffs = []
    for k, v in pc.items():
        if isinstance(v, (dict, list)):
            if not _same_config(hc.get(k), v):
                diffs.append((k, f"config.{k} 与预设不一致"))
        elif k not in hc:
            diffs.append((k, f"缺 config.{k}（预设={v!r}）"))
        elif not _same_config(hc.get(k), v):
            diffs.append((k, f"config.{k} 预设={v!r} 实际={hc.get(k)!r}"))
    for k in hc:
        if k not in pc:
            diffs.append((k, f"多出 config.{k}（实际={str(hc[k])[:60]!r}，预设没写）"))
    return diffs


def _headless_control_rows(preset, dsh_version, factory):
    """仅对已核实的出厂对照臂，记录 Web 比同版 headless 多出的原始条目。"""
    version = version_of(dsh_version)
    if (preset not in ("standard", "ptc") or version not in ("0.4.0-rc.2", "0.4.1-alpha.2")
            or not factory or not all(rid in factory for rid in REGISTRIES)):
        raise ValueError("headlessControl 需要已核实的 DSH 版本、出厂工具入口与 standard 或 ptc 预设")
    ids = ["progress-updates", "tool-document"]
    if preset == "standard" or version == "0.4.1-alpha.2":
        ids.append("tool-cordis")
    rows = {rid: {"id": rid, "name": "@deepseek-ai/dsh-" + rid} for rid in ids}
    if version == "0.4.1-alpha.2":
        rows["tool-cua"] = {"id": "tool-cua", "name": "@deepseek-ai/dsh-tool-cua",
                            "config": {"exposedTool": "cua_run_code" if preset == "standard" else "cua"}}
    return {rid: row for rid, row in rows.items() if rid not in factory}


def compare(prows, dump_text, allow, absent_allow=None, web_only=None, persona_prefix=None, is_win=None,
            dsh_version=None, *, factory=None, headless_control=None, bundle_rows=None, disabled_tools=None):
    bundle_rows = bundle_rows or {}
    if disabled_tools is None:
        # 单独比对预设时，tool-web 整行放行的依据就是实验统一停用它。
        disabled_tools = {"tool-web"}.intersection(prows, allow)
    rows = split_rows(dump_text, unique={"system-prompt", "tool-web", *disabled_tools, *bundle_rows})
    drows = {rid: parse_entry(lines) for rid, lines in rows.items()}
    control_rows = (_headless_control_rows(headless_control, dsh_version, factory)
                    if headless_control is not None else {})
    buckets = {"aligned": [], "translated": [], "absent-in-headless": [], "allowed": [], "mismatch": [], "extra-disabled": []}
    # 公共控制条件独立于预设。恢复到预设原值亦不能重新开启联网。
    if "tool-web" in drows:
        disabled_tools = set(disabled_tools) | {"tool-web"}
    absent_allow = ABSENT_ALLOW if absent_allow is None else absent_allow
    web_only = WEB_ONLY if web_only is None else set(web_only)
    persona_prefix = persona_prefix or FACTORY_PERSONA_PREFIX
    failed_controls = {rid for rid in disabled_tools if drows.get(rid, {}).get("disabled") is not True}
    for rid in sorted(failed_controls):
        buckets["mismatch"].append((rid, "离线评测要求停用此工具，实际配置未确认 disabled: true"))
    # 审计 RT-06：工具面检查无条件执行——预设没有显式工具面行时按“原生执行器”期望值比对，不能跳过。
    want_ptc, got_ptc = preset_wants_ptc(prows), ptc_on(dump_text)
    if headless_control:
        expected = headless_control == "ptc"
        disabled = tuple(drows.get(rid, {}).get("disabled") for rid in REGISTRIES)
        if want_ptc != expected or disabled != (expected, not expected):
            buckets["mismatch"].append(("tool-presentation", "对照臂须显式启用指定的工具入口并关闭另一入口"))
    if want_ptc == got_ptc:
        buckets["aligned"].append(("tool-presentation", "工具面已切 PTC" if got_ptc else "工具面是原生执行器（与预设一致）"))
    else:
        buckets["mismatch"].append(("tool-presentation", "预设要求 PTC，实际不是" if want_ptc else "预设是原生执行器，实际切成了 PTC"))

    # 两个 registry 都要核对。Web 预设可能只声明 tool-presentation，未写参数时应保留同版出厂配置。
    rc2 = version_of(dsh_version) == RC2
    for rid, disabled in zip(REGISTRIES, (want_ptc, not want_ptc)):
        base = (factory or {}).get(rid)
        actual = drows.get(rid)
        declared = prows.get(rid, {})
        if rc2 and rid not in prows:
            declared = prows.get(rid.replace("tool-registry-", "tool-executor-"), {})
        expected = _row_cfg(declared) or (base or {}).get("config", {})
        if actual is None and base is None and not expected:
            continue  # 旧版执行器或仅含局部配置的离线比对
        if (actual is None or "__parse_error__" in actual
                or (base and "name" in base and actual.get("name") != base["name"])
                or actual.get("disabled", False) is not disabled):
            buckets["mismatch"].append((rid, "工具入口缺失、模块名或启用状态不符"))
        elif not _same_config(actual.get("config", {}), expected):
            buckets["mismatch"].append((rid, "工具入口 config 与预设或同版出厂配置不一致"))

    def judge(rid, diffs):
        if not diffs:
            buckets["aligned"].append((rid, "一致"))
            return
        reason, keys = _allow_entry(allow[rid]) if rid in allow else (None, None)
        if rid in allow and (keys is None or all(k in keys for k, _ in diffs)):
            buckets["allowed"].append((rid, reason + "｜" + "; ".join(m for _, m in diffs)[:160]))
        else:
            left = [m for k, m in diffs if not (rid in allow and keys is not None and k in keys)]
            buckets["mismatch"].append((rid, "; ".join(left)[:240]))

    # Compare all bundle insertions and host overrides, including disabled rows and
    # tool-skill, whose bare preset declaration is refined by the package.
    for rid, expected in bundle_rows.items():
        if rid not in drows or not _same_config(dict(drows[rid], id=rid), expected):
            buckets["mismatch"].append((rid, "组合包要求的行缺失或名称、启用状态、配置不一致"))
        else:
            buckets["aligned"].append((rid, f"与已核实的 {FLASH_PACKAGE} 组合包一致"))

    for rid, pr in prows.items():
        if rid in bundle_rows or rid in failed_controls:
            continue
        if rid in EQUIV:
            if rid == "persona":
                suffix = (pr.get("config") or {}).get("suffix")
                prefix = (pr.get("config") or {}).get("prefix")
                prompt = drows.get("system-prompt", {})
                sp = prompt.get("config", {})
                base = ((factory or {}).get("system-prompt") or {}).get("config") or {}
                if suffix is None:
                    suffix = base.get("personaSuffix", "")
                ok = prompt.get("disabled", False) is False and isinstance(sp, dict)
                if ok:
                    actual = sp.get("personaSuffix", "")
                    ok = isinstance(actual, str) and isinstance(suffix, str) and actual.strip() == suffix.strip()
                if ok and prefix is None:
                    ok = "personaPrefix" not in sp or sp["personaPrefix"] == base.get("personaPrefix", persona_prefix)
                elif ok and "personaPrefix" not in sp and omits_default_prefix(dsh_version):
                    # 和转换器一致，旧版只省略去除首尾空白后等于默认值的前缀。
                    ok = isinstance(prefix, str) and prefix.strip() == persona_prefix
                elif ok:
                    ok = isinstance(prefix, str) and sp.get("personaPrefix") == prefix
                buckets["translated" if ok else "mismatch"].append(
                    ("persona", EQUIV["persona"] if ok else "personaSuffix/personaPrefix 与预设不一致"))
                continue
            # 旧版执行器参数。RC2 的转换器把 executor 参数写入上面已检查的 registry。
            if rid in EXECUTORS and not rc2 and _row_cfg(pr):
                dr = drows.get(rid)
                if dr is None:
                    buckets["mismatch"].append((rid, "预设给了执行器参数，但合成配置里没有这一行"))
                else:
                    judge(rid, config_diffs(_row_cfg(pr), _row_cfg(dr)))
            continue
        dr = drows.get(rid)
        if dr is None:
            # 只有确认是「web 专用插件」的行、或在独立的缺席放行表（absent_allow，必须写理由）里的行才允许缺席；
            # 否则说明预设要求的这一行在合成配置里根本没有 —— 那正是「覆盖层被静默忽略 / 漏了一整行」的样子。
            # 审计 R-18（下游#4）：缺席分支不复用 allow，免得“整行被忽略”的门禁又变空。
            if rid in control_rows and pr == control_rows[rid]:
                buckets["absent-in-headless"].append((rid, "对照臂限定为 headless，同版本出厂配置也无此条目"))
            elif rid in web_only:
                buckets["absent-in-headless"].append((rid, "headless base 没有这一行（web 专用插件）"))
            elif rid in absent_allow:
                buckets["allowed"].append((rid, "缺席放行：" + _allow_entry(absent_allow[rid])[0]))
            else:
                buckets["mismatch"].append((rid, "预设要求这一行，但合成配置里没有（覆盖层可能被忽略）"))
            continue
        diffs = []
        pdis = eff_disabled(pr.get("disabled"), is_win)
        hdis = eff_disabled(dr.get("disabled"), is_win)   # 合成配置里也可能留着 !!js（平台条件行），两侧都要按 win32 求值
        if pdis != hdis:
            diffs.append(("disabled", f"disabled 预设={pdis} 实际={hdis}"))
        elif isinstance(pdis, tuple):
            pass  # 两边是同一个认不出的 !!js 表达式：算一致
        hc = _row_cfg(dr, dsh_version=dsh_version)
        pc = _row_cfg(pr, dsh_version=dsh_version, observed=hc)
        judge(rid, diffs + config_diffs(pc, hc))
    # 审计 RT-06：双向比对——合成配置里多出预设没有的行不能静默通过。
    # 预设只列出部分插件。其余启用行要逐项核对同版 CLI 的无插件、无覆盖层出厂配置。
    if "persona" not in prows:
        sp = (drows.get("system-prompt") or {}).get("config") or {}
        bad_persona = []
        suffix = sp.get("personaSuffix")
        if isinstance(suffix, str) and suffix.strip():
            bad_persona.append("合成配置带非空 personaSuffix，但预设没有 persona 行")
        prefix = sp.get("personaPrefix")
        if isinstance(prefix, str) and prefix.strip() and prefix.strip() != persona_prefix.strip():
            bad_persona.append("合成配置 personaPrefix 与出厂默认不同，但预设没有 persona 行")
        if bad_persona:
            buckets["mismatch"].append(("persona", "；".join(bad_persona)))
    for rid, dr in drows.items():
        if rid in prows or rid in bundle_rows or rid in EQUIV_DUMP_ROWS or rid in BASE_DUMP_ROWS or rid in failed_controls:
            continue
        base = (factory or {}).get(rid)
        if eff_disabled(dr.get("disabled"), is_win) is True:
            if rid != "tool-web" and base is not None and eff_disabled(base.get("disabled"), is_win) is not True:
                buckets["mismatch"].append((rid, "覆盖层停用了同版出厂 headless 已启用的行"))
                continue
            buckets["extra-disabled"].append((rid, "合成配置多出预设没有的行，但已停用（记录备查，不判失败）"))
            continue
        if base is not None and "__parse_error__" not in base:
            reason = "与同版出厂 headless 配置一致"
            if rid == "session-log-deepseek":
                # common.patch.yml 必须关闭上传，不能把未覆盖的出厂值判为通过。
                base = dict(base, config={**(base.get("config") or {}), "enabled": False})
                reason = "公共覆盖层已关闭会话日志上传，其余设置与出厂一致"
            # 避免把数值 0 与 YAML false 当作相同配置。
            if _same_config(dr, base):
                buckets["aligned"].append((rid, reason))
                continue
        buckets["mismatch"].append((rid, "合成配置多出预设没有的启用行（headless base/覆盖层带来的配置漂移）"))
    return buckets


def probe_version(cfg):
    try:
        import run_bench
        p = subprocess.run(run_bench.resolve_dsh(cfg) + ["--version"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", env=dict(os.environ, **(cfg.get("env") or {})), timeout=60)
        return (p.stdout or p.stderr).strip() if p.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, SystemExit):
        return None


def check_rc2_shell(bundle):
    settings = bundle["flash-presets"].get("config") or {}
    bash = bundle["fl-bash"]
    if (settings.get("preferFlBash", {}).get("enabled") is not True
            or eff_disabled(bash.get("disabled")) or (bash.get("config") or {}).get("enabled") is not True):
        raise ValueError("Flash 组合包没有启用独占 fl_bash")


def rc2_flash_rows(prows, bundle, factory):
    """RC2 headless 不执行桌面的 composedPreset，显式还原组合包的互斥 Shell。"""
    check_rc2_shell(bundle)
    expected = dict(prows)
    for rid in REMOVED_WORKFLOWS:
        if rid not in factory and expected.get(rid, {}).get("disabled") is True:
            del expected[rid]
    control = "tool-subagent-control"
    if control in prows and "config" not in prows[control] and control in factory:
        expected[control] = dict(prows[control], config=factory[control].get("config"))
    expected["tool-pwsh"] = dict(prows.get("tool-pwsh", {}), disabled=True)
    return expected


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True)
    ap.add_argument("--preset", required=True, help="预设 id，如 standard / ptc / flash-lean-ptc-v3-5")
    ap.add_argument("--dump", required=True, help="该臂的 --dump-config 结果")
    ap.add_argument("--preset-file", default=None)
    ap.add_argument("--presets-dump", default=os.path.join(ROOT, "runs", "_setup", "presets.web.dump.txt"),
                    help="预设来源 dump 的诊断副本路径前缀（实际文件名会带上 DSH 版本与启动器指纹）")
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--dsh-version", default=None, help="实际 dsh --version 输出（setup 会传）；不给就现场探测")
    ap.add_argument("--allow-file", default=ALLOW_FILE, help="按 DSH 版本分节的放行表（默认 bench/fidelity_allow.yml）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    # 空/被截断的 dump 一律拒绝判定（P0-1）：必须在读预设之前拦，否则「预设来源也拿不到」时
    # 会先抛「找不到预设」，把「配置根本没合成出来」这个更要紧的事实盖掉（演练实测）。
    dump_text = open(a.dump, encoding="utf-8").read() if os.path.exists(a.dump) else ""
    parsed_rows = split_rows(dump_text)
    if not dump_text.strip() or len(parsed_rows) < 5:
        print(f"dump 只有 {len(parsed_rows)} 行（<5）：拒绝判定保真，先确认 --dump-config 真的跑通了")
        return 2
    cfg = json.load(open(a.config, encoding="utf-8")) if os.path.exists(a.config) else {}
    ver = a.dsh_version or probe_version(cfg)
    try:
        policy = load_policy(a.allow_file, ver)
    except PolicyError as ex:
        print(f"放行表：{ex}")
        return 2
    try:
        arm = (cfg.get("arms") or {}).get(a.arm) or {}
        bundle = None
        if not a.preset_file and uses_flash_bundle(arm):
            if a.preset != arm["preset"]:
                raise ValueError("待验证预设与组合包实验臂不一致")
            bundle = flash_bundle_rows(cfg, a.arm, ver)
            plugins = bundle["preset-" + a.preset]["config"]["plugins"]
            prows = {r["id"]: r for r in flat(plugins)}
        else:
            text = presets_dump(cfg, a.presets_dump, ver) if not a.preset_file else ""
            prows = preset_rows(a.preset, text, a.preset_file, cfg, a.arm)
        # 离线传入预设文件时可能没有 DSH，仍然严格拒绝未经核实的额外启用行。
        factory = None if a.preset_file else factory_headless_rows(cfg)
        expect = arm.get("expect") or {}
        if bundle and version_of(ver) == RC2 and expect.get("ptcShell") == "fl_bash":
            prows = rc2_flash_rows(prows, bundle, factory)
        control = a.preset if expect.get("headlessControl") is True else None
        buckets = compare(prows, dump_text, policy["allow"], policy["absent_allow"], policy["web_only"],
                          policy["factory_persona_prefix"], dsh_version=ver, factory=factory, headless_control=control,
                          bundle_rows=bundle, disabled_tools=common_disabled_tools(cfg) if arm else None)
    except (ValueError, OSError, yaml.YAMLError) as ex:
        print(f"预设解析失败：{ex}")
        return 2
    lines = [f"# 保真检查：臂 {a.arm} ↔ 预设 {a.preset}", f"# 预设行数 {len(prows)}；合成配置 {a.dump}",
             f"# DSH {version_of(ver)}；放行表 {os.path.basename(a.allow_file)} 节 {policy['id']}", ""]
    for name, title in (("mismatch", "✘ MISMATCH（必须修，否则不许开跑）"), ("allowed", "! 已知差异（写明理由）"),
                        ("translated", "→ 等价翻译"), ("absent-in-headless", "· headless 口径缺失"),
                        ("extra-disabled", "· 额外但已停用的行（记录备查）"), ("aligned", "✔ 一致")):
        if not buckets[name]:
            continue
        lines.append(f"== {title}：{len(buckets[name])}")
        for rid, msg in buckets[name]:
            lines.append(f"   {rid:26s} {msg}")
        lines.append("")
    out = "\n".join(lines)
    print(out)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(out + "\n")
    if a.json:
        print(json.dumps({k: [x[0] for x in v] for k, v in buckets.items()}, ensure_ascii=False))
    return 1 if buckets["mismatch"] else 0


if __name__ == "__main__":
    sys.exit(main())
