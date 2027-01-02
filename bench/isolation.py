#!/usr/bin/env python3
"""隔离层：让被测 AI 只看到“一个普通任务”，看不到任何测试元信息，也尽量碰不到网络和答案。

两种模式（config.json 的 "isolation"）：
  env    —— 默认，Windows/macOS/Linux 都能用。软隔离 + 能做到的硬限制：
            中性随机目录、全新会话目录、专用 DSH_HOME、清洗过的环境变量、指向死端口的代理变量（pip/npm/curl/git 等联网会失败）、
            覆盖层改名去注释、启动前泄漏自检。读权限无法限制（DSH 的沙箱只管写；Windows 上读也不受限）。
  docker —— 严格模式（需要 Docker）。DSH 跑在容器里：只挂载本题工作目录、本臂 profile 和本次会话目录；
            容器只接入一个 internal 网络，网络里唯一能连的是记账代理容器，所以除了模型接口什么都连不上；
            测试包、答案、其它题完全不在容器里。注意：容器里是 Linux，ops 臂（Windows 工具层插件）测到的会是它的 Linux 行为。

所有名字都是中性的：工作目录 = <临时目录>/w/<12 位随机 ID>，profile = p + 6 位随机十六进制，
覆盖层文件 = 1.yml、2.yml……。随机 ID → (臂, 题, 第几次) 的映射只写在 runner 侧的 runs/_map.jsonl。
"""
import hashlib, json, os, re, secrets, shutil, stat, subprocess, sys, tempfile, threading
from urllib.parse import unquote, urlsplit, urlunsplit

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DEAD = "http://127.0.0.1:9"  # 端口 9（discard）上没有服务：走代理的联网请求会立刻失败
NET_BLOCK_ENV = {
    "HTTP_PROXY": DEAD, "HTTPS_PROXY": DEAD, "ALL_PROXY": DEAD, "http_proxy": DEAD, "https_proxy": DEAD, "all_proxy": DEAD,
    "NO_PROXY": "127.0.0.1,localhost,::1", "no_proxy": "127.0.0.1,localhost,::1",  # 模型接口走本机代理，不受影响
    "PIP_NO_INDEX": "1", "PIP_INDEX_URL": DEAD + "/", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
    "NPM_CONFIG_OFFLINE": "true", "NPM_CONFIG_REGISTRY": DEAD + "/", "YARN_ENABLE_NETWORK": "0",
    "GIT_ALLOW_PROTOCOL": "file", "GIT_TERMINAL_PROMPT": "0", "UV_OFFLINE": "1",
}
KEEP_ENV = {"DEEPSEEK_API_KEY", "WB_PROXY_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"}
# 私有真值路径与外部判分命令绝不能出现在被测 agent 进程环境中
PRIVATE_STRIP_ENV = {"OFFICE_BENCH_PRIVATE", "DSHB_PRIVATE_ROOT", "DSHB_EXTERNAL_GRADER"}
# 审计 R-12：评测自己的变量（DSHB_KEY 答案包混淆键、DSHB_NODEKIT 判分用 jest 路径、DSHB_MIN_PAIRS……）
# 一律按前缀剥掉。原来只靠测试关键词正则碰巧剥掉一部分：DSHB_KEY 的值一旦是自定义的就会原样进 agent 环境。
PRIVATE_STRIP_PREFIXES = ("DSHB_", "DSHBENCH_")


def is_private_env(name):
    up = str(name).upper()
    return name in PRIVATE_STRIP_ENV or up.startswith(PRIVATE_STRIP_PREFIXES)

_PROVIDER_DEFAULTS = {
    "deepseek": {
        "kind": "deepseek",
        "protocol": "anthropic",
        "dsh_adapter": "llm-deepseek",
        "pi_ai_api": None,
        "provider_id": "deepseek-official",
        "display_name": "DeepSeek Official",
        "api_key_env": "DEEPSEEK_API_KEY",
        "default_upstream": "https://api.deepseek.com",
        "default_model": "deepseek-flash",
        "api_base_path": "",
        "proxy_path_prefix": "/anthropic",
        "probe_path": "/anthropic/v1/messages",
        "context_window": 128000,
        "max_tokens": 8192,
        "inject_usage": False,
    },
    "wb": {
        "kind": "wb",
        "protocol": "openai",
        "dsh_adapter": "llm-pi-ai",
        "pi_ai_api": "openai-completions",
        "provider_id": "wb-proxy",
        "display_name": "WB Proxy",
        "api_key_env": "WB_PROXY_API_KEY",
        "default_upstream": "http://127.0.0.1:8000",
        "default_model": "deepseek-v4.1-flash",
        "api_base_path": "/v1",
        "proxy_path_prefix": "",
        "probe_path": "/v1/chat/completions",
        "context_window": 400000,
        "max_tokens": 65536,
        "inject_usage": True,
    },
    "openai": {
        "kind": "openai",
        "protocol": "openai",
        "dsh_adapter": "llm-pi-ai",
        "pi_ai_api": "openai-completions",
        "provider_id": "openai-compat",
        "display_name": "OpenAI Compatible",
        "api_key_env": "OPENAI_API_KEY",
        "default_upstream": "https://api.openai.com",
        "default_model": "gpt-4o",
        "api_base_path": "/v1",
        "proxy_path_prefix": "",
        "probe_path": "/v1/chat/completions",
        "context_window": 200000,
        "max_tokens": 16384,
        "inject_usage": True,
    },
    "anthropic": {
        "kind": "anthropic",
        "protocol": "anthropic",
        "dsh_adapter": "llm-pi-ai",
        "pi_ai_api": "anthropic-messages",
        "provider_id": "anthropic-compat",
        "display_name": "Anthropic Compatible",
        "api_key_env": "ANTHROPIC_API_KEY",
        "default_upstream": "https://api.anthropic.com",
        "default_model": "claude-sonnet-4-20250514",
        "api_base_path": "",
        "proxy_path_prefix": "",
        "probe_path": "/v1/messages",
        "context_window": 200000,
        "max_tokens": 16384,
        "inject_usage": False,
    },
}


def checked_headers(headers):
    """配置和独立代理共用同一项检查，避免同一 HTTP 头以不同大小写发送两次。"""
    result = dict(headers or {})
    if len({k.lower() for k in result}) != len(result):
        raise ValueError("extra_headers 的请求头名称重复（忽略大小写），请只保留一个值")
    return result


def model_path(spec):
    """DSH 请求在上游根地址后的路径，供本机启动和默认健康检查共用。"""
    prefix = spec["proxy_path_prefix"].rstrip("/")
    if spec["dsh_adapter"] == "llm-pi-ai":
        prefix += spec["api_base_path"].rstrip("/")
    return prefix + ("/chat/completions" if spec["protocol"] == "openai" else "/v1/messages")


def provider_spec(cfg):
    """统一解析 config 中的 LLM provider 规格（支持 deepseek / wb / openai / anthropic 及 provider_config 覆盖）。"""
    raw = str((cfg or {}).get("llm_provider") or "deepseek").strip().lower()
    aliases = {"openai-compatible": "openai", "openai_compat": "openai", "anthropic-compatible": "anthropic", "claude": "anthropic"}
    kind = aliases.get(raw, raw)
    if kind not in _PROVIDER_DEFAULTS:
        raise SystemExit(f"不支持的 llm_provider「{raw}」（支持：deepseek / wb / openai / anthropic）")
    spec = dict(_PROVIDER_DEFAULTS[kind])
    spec["extra_headers"] = {}
    pconf = (cfg or {}).get("provider_config")
    if isinstance(pconf, dict):
        for k in ("provider_id", "display_name", "api_key_env", "api_base_path", "proxy_path_prefix",
                  "probe_path", "pi_ai_api", "protocol", "dsh_adapter"):
            if pconf.get(k) is not None:
                spec[k] = str(pconf[k])
        for k in ("context_window", "max_tokens"):
            if pconf.get(k) is not None:
                spec[k] = int(pconf[k])
        if "inject_usage" in pconf:
            spec["inject_usage"] = bool(pconf["inject_usage"])
        if isinstance(pconf.get("extra_headers"), dict):
            try:
                spec["extra_headers"] = checked_headers({str(hk): str(hv) for hk, hv in pconf["extra_headers"].items()})
            except ValueError as ex:
                raise SystemExit(f"provider_config.{ex}") from ex
    if not isinstance(pconf, dict) or pconf.get("probe_path") is None:
        spec["probe_path"] = model_path(spec)
    if spec["api_key_env"].upper() == "DSH_HOME":
        raise SystemExit("provider_config.api_key_env 不能使用保留变量 DSH_HOME")
    return spec


def keep_env_keys(cfg=None):
    """返回本次配置中需要保留给 DSH（且免于 leakcheck.scan_env 扫描）的密钥变量名集合。"""
    if not cfg:
        return set(KEEP_ENV)
    return set(KEEP_ENV) | {provider_spec(cfg)["api_key_env"]}


def host_platform(cfg=None):
    """记录这次运行在哪个平台上跑（windows / wsl / linux / darwin）。
    同一个模型在 DSH 桌面端（Windows）和 WSL 上的编程题得分可能差很多（shell、编码、工具链都不同），
    所以平台是实验条件，不同平台的结果不能混在一起做配对比较。config 里 platform_label 可手动覆盖。"""
    if cfg and cfg.get("platform_label"):
        return str(cfg["platform_label"])
    if os.name == "nt":
        return "windows"
    if sys.platform.startswith("linux"):
        try:
            if "microsoft" in open("/proc/sys/kernel/osrelease", encoding="utf-8").read().lower():
                return "wsl"
        except OSError:
            pass
        return "linux"
    return sys.platform


def new_id():
    return secrets.token_hex(6)


def work_root(cfg):
    return os.path.expanduser(cfg.get("work_root") or os.path.join(tempfile.gettempdir(), "w"))


def state_root(cfg):
    """本次运行的会话/存储目录树。刻意**不**与工作目录共父目录：env 模式读权限不受限，
    若和 <临时目录>/w/<ID> 并排，agent 顺手 ls .. 就能看到别的运行的会话记录。"""
    base = cfg.get("state_root") or os.path.join("~", ".local", "share", "wh-state")
    return os.path.expanduser(base)


def dsh_home(cfg, docker=False):
    extra = cfg.get("env")
    if extra is not None and not isinstance(extra, dict):
        raise SystemExit("env 必须是环境变量名到值的映射")
    if any(k.upper() == "DSH_HOME" for k in (extra or {})):
        raise SystemExit("env 不能覆盖 DSH_HOME，请使用顶层 dsh_home")
    # 每题的进程都在不同的工作目录中启动，必须和签发通行证时指向同一目录。
    base = os.path.abspath(os.path.expanduser(cfg.get("dsh_home") or os.path.join("~", ".local", "share", "wh")))
    return base + ("-linux" if docker else "")


def profiles_file():
    return os.path.join(ROOT, "runs", "_setup", "profiles.json")


def profile_of(cfg, arm):
    """臂 → 中性 profile 名。config 里写了就用写的（不建议），否则用 setup 时随机生成并保存的名字。"""
    if cfg["arms"][arm].get("profile"):
        return cfg["arms"][arm]["profile"]
    m = json.load(open(profiles_file(), encoding="utf-8")) if os.path.exists(profiles_file()) else {}
    if arm not in m:
        raise SystemExit("还没有为各臂建 profile：请先运行 bench.py setup")
    return m[arm]


def assign_profiles(cfg):
    path = profiles_file(); os.makedirs(os.path.dirname(path), exist_ok=True)
    m = json.load(open(path, encoding="utf-8")) if os.path.exists(path) else {}
    for arm in cfg["arms"]:
        m.setdefault(arm, "p" + secrets.token_hex(3))
    json.dump(m, open(path, "w", encoding="utf-8"), indent=1)
    return m


def _strip_comments(text):
    return "\n".join(l for l in text.splitlines() if not l.startswith("#")).strip() + "\n"


def _yq(p):
    return "'" + p.replace("\\", "/").replace("'", "''") + "'"


_YAML_SAFE_RX = re.compile(r"^[A-Za-z0-9._/@ -]+$")


def _yval(s):
    """YAML 标量安全输出：含冒号/井号等特殊字符（如 OpenRouter/Ollama 模型名 `qwen2.5:72b`）时自动单引号转义。"""
    s = str(s)
    if (not s or s.lower() in {"off", "on", "yes", "no", "true", "false", "null"}
            or not _YAML_SAFE_RX.match(s) or s.startswith((" ", "-", "?")) or s.endswith(" ")):
        return "'" + s.replace("'", "''") + "'"
    return s


def patch_texts(paths):
    for path in paths:
        src = path if os.path.isabs(path) else os.path.join(ROOT, path)
        with open(src, encoding="utf-8") as f:
            yield _strip_comments(f.read())


_EFFORT_RX = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _uses_effort_map(cfg):
    """作答取实测版本，setup 探针和独立生成覆盖层时取目标版本。"""
    import preset_fidelity as pf
    raw = (cfg.get("_experiment") or {}).get("dsh_version") or cfg.get("dsh_version_pin")
    version = pf.semver_key(pf.version_of(raw))
    return version is not None and version >= pf.semver_key(pf.RC2)


def reasoning_spec(cfg):
    """审计 R-19（下游#6）：固定 reasoning effort。

    DSH 的覆盖层对 agent-default-model.config 是整块替换，用户桌面配置里的 reasoningEffort 会被丢掉，
    评测实际跑在网关默认档；手写的模型条目又不声明 reasoningEfforts，adapter 只认 ['off']，
    直接传 high/max 会抛 UNSUPPORTED_REASONING_EFFORT。所以两处都要写：
      config.reasoning_effort  → agent-default-model.config.reasoningEffort
      config.reasoning_efforts → 模型条目的 reasoningEfforts（不写就只声明 [reasoning_effort]）
    返回 (effort 或 None, efforts 列表或 None)。None = 不固定，沿用 provider 默认档（运行记录里会写明）。"""
    effort = (cfg or {}).get("reasoning_effort")
    efforts = (cfg or {}).get("reasoning_efforts")
    if effort in (None, ""):
        if efforts not in (None, [], ""):
            raise SystemExit("config.reasoning_efforts 只在设置了 reasoning_effort 时才有意义（单写列表不会固定档位）")
        return None, None
    effort = str(effort).strip()
    if not _EFFORT_RX.match(effort):
        raise SystemExit(f"config.reasoning_effort 取值不合法：{effort!r}（只允许字母、数字、- 和 _，例如 high / max）")
    if efforts in (None, "", []):
        efforts = [effort]
    if not isinstance(efforts, list) or not all(isinstance(x, str) and _EFFORT_RX.match(x) for x in efforts):
        raise SystemExit("config.reasoning_efforts 必须是字符串列表，例如 [\"off\", \"high\", \"max\"]")
    if effort not in efforts:
        raise SystemExit(f"config.reasoning_effort={effort!r} 不在 reasoning_efforts={efforts} 里：模型条目没声明的档位 DSH 会拒绝")
    efforts = list(dict.fromkeys(efforts))
    if efforts == ["off"] and provider_spec(cfg)["dsh_adapter"] == "llm-pi-ai" and _uses_effort_map(cfg):
        raise SystemExit("此版本的 llm-pi-ai 不接受仅含 off 的 reasoning_efforts，请同时声明模型支持的非 off 档位")
    return effort, efforts


def materialize_patches(cfg, arm, sdir, base_url, sess_dir, store_dir):
    """把覆盖层复制成中性文件名（去掉注释），再加一层“本次运行”覆盖层：模型请求指向记账代理、会话与存储写到本次专属目录。"""
    # 审计 RT-01：c/（覆盖层）以只读挂进容器；s/（会话）与 t/（存储）是独立可写卷，宿主可信事件不在这里。
    cdir = os.path.join(sdir, "c"); os.makedirs(cdir, exist_ok=True)
    os.makedirs(os.path.join(sdir, "s"), exist_ok=True)
    os.makedirs(os.path.join(sdir, "t"), exist_ok=True)
    paths = cfg.get("common_patches", []) + cfg["arms"][arm].get("patches", [])
    out = []
    for i, text in enumerate(patch_texts(paths), 1):
        dst = os.path.join(cdir, f"{i}.yml")
        with open(dst, "w", encoding="utf-8") as f:
            f.write(text)
        out.append(dst)
    run = os.path.join(cdir, f"{len(paths) + 1}.yml")
    spec = provider_spec(cfg)
    model = cfg.get("model") or spec["default_model"]
    effort, efforts = reasoning_spec(cfg)
    eff_line = f"    reasoningEffort: {_yval(effort)}\n" if effort else ""
    if spec["dsh_adapter"] == "llm-pi-ai":  # v1.3：统一支持 wb / openai / anthropic 通用 provider
        api_base = base_url.rstrip("/") + spec["api_base_path"]
        ymodel = _yval(model)
        efforts_line = ""
        if efforts:
            if _uses_effort_map(cfg):
                # 从 RC2 起，llm-pi-ai 按档位映射 wire 值，off 对应 null。
                declaration = json.dumps({level: None if level == "off" else level for level in efforts})
            else:
                declaration = "[" + ", ".join(_yval(x) for x in efforts) + "]"
            efforts_line = f"            reasoningEfforts: {declaration}\n"
        with open(run, "w", encoding="utf-8") as f:
            f.write(
                f"- id: llm-pi-ai\n  config:\n    providers:\n      {spec['provider_id']}:\n"
                f"        displayName: {_yval(spec['display_name'])}\n"
                f"        apiKeyEnv: {spec['api_key_env']}\n        api: {spec['pi_ai_api']}\n"
                f"        baseURL: {api_base}\n        defaultInput: [text]\n        models:\n"
                f"          - id: {ymodel}\n            name: {ymodel}\n            contextWindow: {spec['context_window']}\n"
                f"            maxTokens: {spec['max_tokens']}\n            input: [text]\n" + efforts_line +
                f"- id: agent-default-model\n  config:\n    provider: {spec['provider_id']}\n    model: {ymodel}\n" + eff_line +
                f"- id: session-persistence-jsonl\n  config:\n    root: {_yq(sess_dir)}\n"
                f"- id: storage-json\n  config:\n    root: {_yq(store_dir)}\n")
        return out + [run]
    # 官方 DeepSeek 串：显式把 agent-default-model 也写进来，避免 common.patch.yml 里的模型覆盖 config.model
    # （llm-deepseek 的模型条目是适配器内置的，这里只能固定 agent-default-model.config.reasoningEffort）
    with open(run, "w", encoding="utf-8") as f:
        f.write(
            f"- id: llm-deepseek\n  config:\n    baseURL: {base_url}\n"
            f"- id: agent-default-model\n  config:\n    provider: {spec['provider_id']}\n    model: {_yval(model)}\n" + eff_line +
            f"- id: session-persistence-jsonl\n  config:\n    root: {_yq(sess_dir)}\n"
            f"- id: storage-json\n  config:\n    root: {_yq(store_dir)}\n")
    return out + [run]


def base_url(cfg, port, docker, route=""):
    # 模型请求先经过本机记账代理：deepseek 走 /anthropic，其余通用路线直连代理根路径
    host = f"px{port}:8080" if docker else f"127.0.0.1:{port}"
    spec = provider_spec(cfg)
    return f"http://{host}{route}{spec['proxy_path_prefix']}"


def clean_env(cfg, home, rx):
    """从当前环境出发：去掉名字或值里带测试关键词的变量、PATH 里带关键词的条目；再加上断网变量和 DSH 运行变量。"""
    spec = provider_spec(cfg)
    active_key = spec["api_key_env"]
    other_keys = (KEEP_ENV - {active_key}) | PRIVATE_STRIP_ENV
    env = {}
    for k, v in os.environ.items():
        if k in other_keys or is_private_env(k):
            continue  # 隔离非当前路由的 API Key、私有真值路径与评测自身变量，避免串路由或泄题
        if k == active_key:
            env[k] = v; continue
        if k.upper().startswith("DSH_"):
            # 宿主开关（如 DSH_FL_BASH / DSH_FLASH_SH）能覆盖插件配置。只接受下方固定值和计入实验的 cfg.env。
            continue
        if k.upper() == "PATH":
            env[k] = os.pathsep.join(x for x in v.split(os.pathsep) if not rx.search(x)); continue
        if rx.search(k) or rx.search(v):
            continue
        env[k] = v
    if cfg.get("block_network_env", True):
        env.update(NET_BLOCK_ENV)
    env["DSH_HOME"] = home
    env["DSH_PERMISSION_MODE"] = cfg.get("permission_mode", "danger-full-access")
    env["DSH_TELEMETRY_MODE"] = "DISABLED"
    env.update({k: str(v) for k, v in (cfg.get("env") or {}).items() if k.upper() != "DSH_HOME"})
    for pk in [k for k in env if is_private_env(k)]:
        env.pop(pk, None)
    extra = (active_key,) if active_key != "DEEPSEEK_API_KEY" else ()
    for k, v in load_credentials(home, include_deepseek=(active_key == "DEEPSEEK_API_KEY"), extra_keys=extra).items():
        if k not in other_keys:
            env.setdefault(k, v)  # 凭据文件里的当前路由 key 直接进子进程环境，否则 dsh 会报 MISSING_CREDENTIAL
    return env


# 只注入「本批实验真正需要的」密钥。DEEPSEEK_API_KEY（官方渠道）默认不注入，避免污染 wb-proxy 路由。
CRED_NAMES = ("WB_PROXY_API_KEY", "HF_TOKEN")


def load_credentials(home, include_deepseek=False, extra_keys=()):
    """从专用 DSH_HOME 的 .credentials.yaml / .env 里取凭据（不打印、不落盘）。
    默认只取 CRED_NAMES（不含 DEEPSEEK_API_KEY，避免污染 wb-proxy 路由）；官方/通用路由可显式指定 include_deepseek 或 extra_keys。"""
    import re as _re
    allowed = set(CRED_NAMES) | set(extra_keys or ())
    if include_deepseek:
        allowed.add("DEEPSEEK_API_KEY")
    got = {}
    pats = ((".credentials.yaml", r"^\s*([A-Za-z0-9_]+)\s*:\s*['\"]?([^'\"\s#]+)"),
            (".env", r"^\s*(?:export\s+)?([A-Za-z0-9_]+)\s*=\s*['\"]?([^'\"\s#]+)"))
    for fn, pat in pats:
        p = os.path.join(home, fn)
        if not os.path.exists(p):
            continue
        try:
            for line in open(p, encoding="utf-8", errors="replace"):
                m = _re.match(pat, line)
                if m and m.group(1) in allowed and m.group(2):
                    got.setdefault(m.group(1), m.group(2))
        except Exception:
            continue
    return got


def link_node_modules(wdir, src):
    """JS 题：把 agent 侧的 jest/babel 副本挂进工作目录，模型在断网时也能自己跑测试（各臂一样）。
    src 应当是 agent_nodekit() 给的副本，而不是判分器自己用的那一份（审计 R-04）。"""
    import grade
    dst = os.path.join(wdir, "node_modules")
    if not os.path.exists(dst):
        grade._link_dir(src, dst)
    return dst


def unlink_node_modules(wdir):
    p = os.path.join(wdir, "node_modules")
    if os.path.islink(p) or (os.name == "nt" and os.path.isdir(p) and _is_junction(p)):
        _unlink_link(p, os.lstat(p))


def _is_junction(p):
    try:
        return bool(os.lstat(p).st_file_attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except Exception:
        return False


def is_link_like(path, st=None):
    """审计 RT-02：symlink / NTFS junction / 其它 reparse point 一律按链接处理（绝不跟随或递归删除目标）。"""
    try:
        st = st or os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & 0x400)


def _unlink_link(p, st):
    """只删除链接本身，不触碰链接目标。"""
    try:
        if os.name == "nt" and stat.S_ISDIR(st.st_mode):
            os.rmdir(p)          # junction / 目录符号链接
        else:
            os.unlink(p)
    except OSError:
        try:
            os.chmod(p, 0o700); os.unlink(p)
        except OSError:
            pass


def safe_remove_tree(root, _depth=0):
    """审计 RT-02：删除 agent 可写树时绝不跟随链接/junction/reparse point（链接只删链接本身）。"""
    if not root or _depth > 128:
        return
    try:
        st = os.lstat(root)
    except OSError:
        return
    if is_link_like(root, st) or not stat.S_ISDIR(st.st_mode):
        _unlink_link(root, st); return
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    try:
        with os.scandir(root) as it:
            names = [e.name for e in it]
    except OSError:
        names = []
    for n in names:
        p = os.path.join(root, n)
        try:
            cst = os.lstat(p)
        except OSError:
            continue
        if is_link_like(p, cst) or not stat.S_ISDIR(cst.st_mode):
            _unlink_link(p, cst)
        else:
            safe_remove_tree(p, _depth + 1)
    try:
        os.rmdir(root)
    except OSError:
        pass


def safe_archive_tree(src, dst, max_files=20000, max_bytes=512 * 1024 * 1024):
    """审计 RT-02：把 agent 可写目录（session/storage/work）归档到宿主 ldir。

    语义：src 必须是真实目录（symlink/junction 顶层直接拒绝）；递归只用 lstat/scandir，不跟随任何链接；
    链接/越界/特殊文件/超出文件数或字节上限的条目一律跳过并记入返回的 issues 列表（fail-closed，绝不把链接目标拷进归档）。
    目标目录写失败抛 OSError（由调用方按 archive_error 处理）。跨盘时也只用普通文件读写，不走会跟随链接的 shutil.move。
    """
    issues = []
    if not src or not os.path.lexists(src):
        return issues
    try:
        st = os.lstat(src)
    except OSError as ex:
        return [f"无法检查 {src}: {ex}"]
    if is_link_like(src, st):
        return ["顶层是符号链接/目录联接：拒绝归档"]
    if not stat.S_ISDIR(st.st_mode):
        return ["顶层不是真实目录：拒绝归档"]
    src_real = os.path.realpath(src)
    os.makedirs(dst, exist_ok=True)
    files_copied = 0
    bytes_copied = 0
    stack = [(src, dst, 0, frozenset())]
    while stack:
        sdir, ddir, depth, ancestors = stack.pop()
        if depth > 128:
            issues.append("目录层级超过 128：拒绝继续归档"); continue
        try:
            dst_st = os.lstat(sdir)
        except OSError as ex:
            issues.append(f"无法读取源目录：{ex}"); continue
        if is_link_like(sdir, dst_st) or not stat.S_ISDIR(dst_st.st_mode):
            issues.append("遇到链接/非目录：拒绝归档"); continue
        key = (dst_st.st_dev, dst_st.st_ino) if dst_st.st_ino else os.path.realpath(sdir)
        if key in ancestors:
            issues.append("目录自环：拒绝归档"); continue
        try:
            with os.scandir(sdir) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as ex:
            issues.append(f"无法列目录：{ex}"); continue
        next_anc = ancestors | {key}
        for e in entries:
            sp = os.path.join(sdir, e.name)
            dp = os.path.join(ddir, e.name)
            rel = os.path.relpath(sp, src).replace(os.sep, "/")
            try:
                est = e.stat(follow_symlinks=False)
            except OSError as ex:
                issues.append(f"{rel}: 无法 lstat（{ex}）"); continue
            if is_link_like(sp, est):
                issues.append(f"{rel}: 符号链接/目录联接已跳过（不跟随）"); continue
            try:
                rp = os.path.realpath(sp)
                if os.path.commonpath([os.path.normcase(rp), os.path.normcase(src_real)]) != os.path.normcase(src_real):
                    issues.append(f"{rel}: realpath 越出源目录，已跳过"); continue
            except (OSError, ValueError):
                issues.append(f"{rel}: realpath 校验失败，已跳过"); continue
            if stat.S_ISDIR(est.st_mode):
                os.makedirs(dp, exist_ok=True)
                stack.append((sp, dp, depth + 1, next_anc))
            elif stat.S_ISREG(est.st_mode):
                if files_copied + 1 > max_files:
                    issues.append(f"{rel}: 文件数超过上限 {max_files}，停止归档"); stack.clear(); break
                if bytes_copied + int(est.st_size) > max_bytes:
                    issues.append(f"{rel}: 总字节超过上限 {max_bytes}，停止归档"); stack.clear(); break
                files_copied += 1; bytes_copied += int(est.st_size)
                with open(sp, "rb") as rf, open(dp, "wb") as wf:
                    shutil.copyfileobj(rf, wf, length=1 << 20)
                try:
                    os.chmod(dp, stat.S_IMODE(est.st_mode) & 0o777)
                except OSError:
                    pass
            else:
                issues.append(f"{rel}: 非常规文件已跳过")
    return issues


# ------------------------------------------------------------------ JS 工具包：判分侧与作答侧分开（审计 R-04）
# env 模式下工作目录里的 node_modules 原来直接链到判分器自己用的 ~/.cache/nodekit：链接可写，
# agent 改 node_modules/jest/... 就等于改了之后所有臂、所有遍的 JS 题，连 after 阶段判分用的 jest 也一起改了。
# 现在：作答侧链到一份只读副本（<state_root>/k<代号>/node_modules），每次 JS 运行前后核对副本和判分侧原件的指纹；
# 变了 → 这次运行记 nodekit_tampered（并算 leak_suspect），副本作废、下一题重建新一代副本（旧副本留给仍在跑的运行）。
_KIT_LOCK = threading.Lock()
_KITS = {}  # 判分侧 node_modules 绝对路径 -> {"dir": 副本 node_modules, "fp": 副本指纹, "src_fp": 原件指纹}


def tree_fingerprint(root):
    """目录树指纹：相对路径 + 类型 + 大小 + mtime_ns（软链记目标）。比逐字节哈希快两个数量级，
    足以发现“改了某个文件”；有意伪造 mtime 的篡改不在 env 模式的防护范围内（那需要 docker）。"""
    h = hashlib.sha256()
    if not os.path.isdir(root):
        return None
    for d, dirs, files in os.walk(root, followlinks=False):
        dirs.sort(); files.sort()
        rel = os.path.relpath(d, root).replace(os.sep, "/")
        h.update(b"D" + rel.encode("utf-8", "surrogateescape") + b"\0")
        for n in dirs + files:
            p = os.path.join(d, n)
            try:
                st = os.lstat(p)
            except OSError:
                h.update(b"?" + n.encode("utf-8", "surrogateescape")); continue
            if stat.S_ISLNK(st.st_mode):
                try:
                    tgt = os.readlink(p)
                except OSError:
                    tgt = ""
                h.update(b"L" + n.encode("utf-8", "surrogateescape") + b"\0" + tgt.encode("utf-8", "surrogateescape"))
            elif stat.S_ISREG(st.st_mode):
                h.update(b"F%s\0%d\0%d" % (n.encode("utf-8", "surrogateescape"), st.st_size, st.st_mtime_ns))
    return h.hexdigest()


def _set_readonly(root):
    for d, dirs, files in os.walk(root, topdown=False, followlinks=False):
        for n in files:
            p = os.path.join(d, n)
            try:
                if not os.path.islink(p):
                    os.chmod(p, stat.S_IMODE(os.lstat(p).st_mode) & ~0o222)
            except OSError:
                pass
        if os.name != "nt":
            try:
                os.chmod(d, stat.S_IMODE(os.lstat(d).st_mode) & ~0o222)
            except OSError:
                pass


def _force_rmtree(root):
    def onerr(func, path, _exc):
        try:
            os.chmod(os.path.dirname(path), 0o755)
            os.chmod(path, 0o755 if os.path.isdir(path) else 0o644)
            func(path)
        except OSError:
            pass
    if os.path.isdir(root):
        for d, dirs, files in os.walk(root, followlinks=False):
            try:
                os.chmod(d, 0o755)
            except OSError:
                pass
        if sys.version_info >= (3, 12):
            shutil.rmtree(root, onexc=onerr)
        else:
            shutil.rmtree(root, onerror=onerr)


def agent_nodekit(cfg, src):
    """返回 (作答侧 node_modules 副本路径, 当时的副本指纹, 当时的原件指纹)。副本按需建，一次 bench 进程内复用。"""
    src = os.path.abspath(src)
    with _KIT_LOCK:
        kit = _KITS.get(src)
        if kit is None:
            base = os.path.join(state_root(cfg), "k" + secrets.token_hex(3))
            dst = os.path.join(base, "node_modules")
            os.makedirs(base, exist_ok=True)
            shutil.copytree(src, dst, symlinks=True)
            _set_readonly(dst)
            kit = {"dir": dst, "fp": tree_fingerprint(dst), "src_fp": tree_fingerprint(src)}
            _KITS[src] = kit
        return kit["dir"], kit["fp"], kit["src_fp"]


def check_agent_nodekit(src, kit_dir, kit_fp, src_fp):
    """一次 JS 运行结束后核对：作答侧副本或判分侧原件被改过就返回问题列表（空 = 没动过），并让副本作废。"""
    src = os.path.abspath(src)
    problems = []
    if tree_fingerprint(kit_dir) != kit_fp:
        problems.append("agent 侧 node_modules 副本被改动")
    if tree_fingerprint(src) != src_fp:
        problems.append("判分侧 nodekit 原件被改动")
    if problems:
        with _KIT_LOCK:
            if (_KITS.get(src) or {}).get("dir") == kit_dir:
                _KITS.pop(src, None)  # 下一题重建；旧副本可能还挂在并行运行的工作目录里，不在这里删
    return problems


def release_nodekits():
    """bench 进程收尾：删掉本进程建的作答侧副本。"""
    with _KIT_LOCK:
        kits = list(_KITS.values()); _KITS.clear()
    for kit in kits:
        _force_rmtree(os.path.dirname(kit["dir"]))


# ------------------------------------------------------------------ 运行目录与包目录（审计 R-17，下游#3）
def stripped_path_entries(rx):
    """clean_env 会从 PATH 里剥掉的条目（命中测试关键词）。包内 venv 的 bin/Scripts 就在其中。"""
    raw = os.environ.get("PATH") or os.environ.get("Path") or ""
    return [x for x in raw.split(os.pathsep) if x and rx.search(x)]


def _inside(path, root):
    try:
        path, root = os.path.normcase(os.path.abspath(path)), os.path.normcase(os.path.abspath(root))
        return os.path.commonpath([path, root]) == root
    except ValueError:  # Windows 跨盘符
        return False


def path_hazards(cfg, rx, dsh_cmd=None, root=None):
    """哪些运行路径会让每次运行都被拦（block）或被事后筛查标成疑似偷看（suspect）。

    包根目录名本身（例如 dsh-bench-v1.3.0）命中关键词并不会拦运行：覆盖层在启动前会复制成
    <state_root>/<ID>/c/N.yml 中性副本，启动前自检扫的是这些副本和 argv，从不扫包根目录。
    真正会拦的是下面这些路径出现在启动现场（环境变量 / argv / 覆盖层）且命中关键词：
      dsh_home   → 进 DSH_HOME 环境变量；work_root → 就是 agent 的工作目录；
      state_root → 会话/存储目录写进本次运行覆盖层；dsh 入口 JS 与其它命令参数 → 进 argv。
    放在包目录下面但没命中关键词：run_precheck 会在开跑前直接拒绝（审计 RT-09，与 README 口径一致）；
    即使强行绕过，事后筛查也会把包根路径当“碰到了 runner 侧”，agent 输出一出现工作目录绝对路径就被标疑似偷看。
    返回 [(级别, 名称, 路径, 原因)]。"""
    root = os.path.abspath(root or ROOT)
    out = []
    items = [("work_root", work_root(cfg)), ("state_root", state_root(cfg)), ("dsh_home", dsh_home(cfg))]
    for i, a in enumerate(dsh_cmd or []):
        if i == 0 and not os.path.isabs(str(a)):
            continue
        if os.path.isabs(str(a)) or os.path.exists(str(a)):
            items.append(("dsh 命令参数" if i else "dsh 启动程序", str(a)))
    for name, p in items:
        ap = os.path.abspath(os.path.expanduser(p))
        m = rx.search(ap)
        if m:
            out.append(("block", name, ap, f"路径命中测试关键词“{m.group(0)}”，开跑前会被 run_precheck 直接拒绝（启动前自检也会拦成 leak_blocked）"))
        elif _inside(ap, root):
            out.append(("suspect", name, ap, "放在测试包目录下面：开跑前会被 run_precheck 直接拒绝（事后筛查也会把这个路径当成碰到了 runner 侧/疑似偷看）"))
    return out


# ------------------------------------------------------------------ docker 严格模式
IMAGE = "localhost/wk-agent:1"
NET = "wk-int"
C_WORK, C_HOME, C_STATE = "/srv/work", "/srv/h", "/srv/x"


def docker(*args, timeout=600, check=False):
    p = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout)
    if check and p.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:3])} 失败：{(p.stderr or p.stdout)[-600:]}")
    return p


def docker_build(cfg):
    ver = cfg.get("dsh_version_pin", "")
    ver = ver if ver and not ver.startswith("填") else "latest"
    docker("build", "-t", IMAGE, "--build-arg", f"DSH_VERSION={ver}", os.path.join(ROOT, "docker"), timeout=3600, check=True)
    if docker("network", "inspect", NET).returncode != 0:
        docker("network", "create", "--internal", NET, check=True)  # internal：这个网络里的容器出不了外网


def docker_user():
    return [] if os.name == "nt" else ["--user", f"{os.getuid()}:{os.getgid()}"]


def docker_setup_profile(cfg, prof, plugins):
    """在一个“有网”的一次性容器里建 profile、装插件（装插件需要下载）；之后跑题的容器都没有外网。"""
    home = dsh_home(cfg, docker=True); os.makedirs(home, exist_ok=True)
    cmd = f"dsh --profile {prof} --from-default-profile headless --dump-config >/dev/null"
    for pl in plugins:
        cmd += f" && dsh plugin --profile {prof} add {pl}"
    return docker("run", "--rm", *docker_user(), "-e", f"DSH_HOME={C_HOME}", "-e", "HOME=/tmp/u", "--tmpfs", "/tmp",
                  "-v", f"{home}:{C_HOME}", IMAGE, "sh", "-c", cmd, timeout=1800)


def net_for_port(port):
    """审计 R-14：每个记账代理（= 每个槽）一个独立的 internal 网络。原来所有臂共用 wk-int，
    任何一个 DSH 容器都能连到别的臂的代理，把请求记到别人头上。"""
    return f"{NET}-{int(port)}"


_PROXY_NETS = {}
_PROXY_SECRETS = {}


def docker_start_proxy(port, log_dir, log_name, upstream, inject_usage=False, extra_headers=None, image=None,
                       tag_token=None):
    """记账代理容器：同时接入默认网络（出外网）和本槽独占的 internal 网络（给 DSH 容器用，别名 px<端口>）；
    端口发布到本机，runner 用它打标签（/__tag 要带 tag_token，见 usage_proxy）。
    审计 RT-05：extra_headers 与带 userinfo 的 upstream 认证写入宿主私有 0600 JSON 文件、只读挂载进代理容器；
    docker run argv/Config.Args 里只有文件路径，没有 header 值/密码/users 明文。"""
    name = f"wk-px-{port}-{new_id()}"
    net = net_for_port(port)
    url = urlsplit(str(upstream))
    safe_upstream = str(upstream)
    payload = {}
    if extra_headers:
        payload["headers"] = {str(k): str(v) for k, v in dict(extra_headers).items()}
    if url.username is not None or url.password is not None:
        payload["upstream_auth"] = {"username": unquote(url.username or ""), "password": unquote(url.password or "")}
        host = url.hostname or ""
        if ":" in host and not host.startswith("["):
            host = "[" + host + "]"
        safe_upstream = urlunsplit((url.scheme, host + (f":{url.port}" if url.port else ""), url.path, url.query, url.fragment))
    secret_mount_args, secret_cli_args = [], []
    if payload:
        secdir = tempfile.mkdtemp(prefix="wk-pxsec-")
        try:
            os.chmod(secdir, 0o700)
            spath = os.path.join(secdir, "secrets.json")
            fd = os.open(spath, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            try:
                os.chmod(spath, 0o600)
            except OSError:
                pass
        except BaseException:
            shutil.rmtree(secdir, ignore_errors=True)
            raise
        _PROXY_SECRETS[name] = secdir
        secret_mount_args = ["-v", f"{secdir}:/run/wk-secrets:ro"]
        secret_cli_args = ["--secrets-file", "/run/wk-secrets/secrets.json"]
    try:
        if docker("network", "inspect", net).returncode != 0:
            docker("network", "create", "--internal", net, check=True)
        _PROXY_NETS[name] = net
        run_args = ["run", "-d", "--name", name, *docker_user(), "-p", f"127.0.0.1:{port}:8080",
                    "-v", f"{HERE}:/app:ro", "-v", f"{log_dir}:/logs", *secret_mount_args]
        if tag_token:
            run_args += ["-e", "WK_TAG_TOKEN"]  # 只写变量名：值从 docker CLI 进程环境里取，不进命令行
        run_args += ["--entrypoint", "python3", image or IMAGE, "/app/usage_proxy.py", "--port", "8080", "--bind", "0.0.0.0",
                     "--log", f"/logs/{log_name}", "--upstream", safe_upstream,
                     *(["--inject-usage"] if inject_usage else []), *secret_cli_args,
                     "--error-marker", f"/logs/{log_name}.errors.jsonl",
                     *(["--tag-token-env", "WK_TAG_TOKEN"] if tag_token else [])]
        _docker_env(run_args, {"WK_TAG_TOKEN": tag_token} if tag_token else None)
        docker("network", "connect", "--alias", f"px{port}", net, name, check=True)
    except BaseException:
        try:
            docker_stop_proxy(name)
        except (OSError, subprocess.SubprocessError):
            pass
        sd = _PROXY_SECRETS.pop(name, None)
        if sd:
            shutil.rmtree(sd, ignore_errors=True)
        raise
    return name


def _docker_env(args, extra_env=None, timeout=600):
    env = dict(os.environ, **(extra_env or {})) if extra_env else None
    p = subprocess.run(["docker", *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=timeout, env=env)
    if p.returncode != 0:
        raise SystemExit(f"docker {' '.join(args[:3])} 失败：{(p.stderr or p.stdout)[-600:]}")
    return p


def docker_stop_proxy(name):
    docker("rm", "-f", name)
    secdir = _PROXY_SECRETS.pop(name, None)
    if secdir:
        shutil.rmtree(secdir, ignore_errors=True)
    net = _PROXY_NETS.pop(name, None)
    if net:
        docker("network", "rm", net)  # 还有容器挂着时会失败，无所谓：下次同端口复用


def docker_cli_env(cfg, env):
    """跑 docker CLI 时用的环境：当前路由的密钥只放在 docker CLI 进程的环境里，docker_cmd 里只写 `-e 名字`，
    密钥明文不进命令行（ps / docker inspect 的 Args 看不到）。审计 R-14 / RT-05：cfg.env 的值同样只经环境传。"""
    out = dict(os.environ)
    key = provider_spec(cfg)["api_key_env"]
    if env and env.get(key):
        out[key] = env[key]
    for k in (cfg.get("env") or {}):
        k = str(k)
        if is_private_env(k):
            continue
        if env and k in env:
            out[k] = str(env[k])
    return out


def home_mount_mode(cfg):
    mode = cfg.get("docker_home_mount", "profile-ro")
    if mode not in ("profile-ro", "rw"):
        raise SystemExit("docker_home_mount 只能是 profile-ro 或 rw")
    return mode


def docker_home_mounts(cfg, prof):
    """审计 R-14：默认只把这一臂的 profile 只读挂进去（DSH_HOME 本身是容器内的临时目录），
    别的臂的 profile、.credentials.yaml / .env 都不在容器里。会话与存储本来就重定向到 /srv/x。
    rw 仅用于需要写入当前 profile 的诊断作答，仍隔离其它 profile。"""
    home = dsh_home(cfg, docker=True)
    mode = home_mount_mode(cfg)
    if mode == "rw" and not cfg.get("_unverified"):
        raise SystemExit("可写的 docker_home_mount=rw 仅限显式 --unverified 诊断")
    access = "rw" if mode == "rw" else "ro"
    return ["--tmpfs", f"{C_HOME}:rw,mode=1777",
            "-v", f"{os.path.join(home, 'profiles', prof)}:{C_HOME}/profiles/{prof}:{access}"]


def docker_cmd(cfg, rid, prof, wdir, sdir, patches, env, prompt, javascript=False, net=None):
    """把本机路径换成容器内路径，拼出 docker run 命令。容器内只有：/srv/work（本题）、/srv/h/profiles/<本臂>（只读）、
    /srv/x（本次会话与覆盖层）。net = 本槽记账代理所在的 internal 网络（net_for_port）。
    当前路由的密钥只写 `-e 名字`：跑这条命令时要用 docker_cli_env(cfg, env) 作为 docker CLI 的环境。"""
    cpatches = [C_STATE + "/c/" + os.path.basename(p) for p in patches]
    active_key = provider_spec(cfg)["api_key_env"]
    cfg_env_keys = {str(k) for k in (cfg.get("env") or {}) if not is_private_env(str(k))}
    envs = []
    allow_keys = list(NET_BLOCK_ENV) + [active_key, "DSH_PERMISSION_MODE", "DSH_TELEMETRY_MODE"] + list((cfg.get("env") or {}))
    seen_k = set()
    for k in allow_keys:
        if k in seen_k or is_private_env(k):
            continue
        seen_k.add(k)
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            continue  # 容器网络本身是 --internal（真断网）；再塞死代理反而可能把发往 px<端口> 记账代理的请求也带进死代理
        if k == active_key:
            if k in env:
                envs += ["-e", k]  # 值从 docker CLI 的环境里取（docker_cli_env），不把明文写进命令行
            continue
        if k in cfg_env_keys:
            if k in env:
                envs += ["-e", k]  # 审计 RT-05：cfg.env 的字面值也不进 argv，由 docker_cli_env 注入 docker CLI 环境
            continue
        if k in env:
            envs += ["-e", f"{k}={env[k]}"]
    cmd = ["docker", "run", "--rm", "--name", f"wk-{rid}", "--network", net or NET, *docker_user(),
           "--tmpfs", "/tmp", "-e", "HOME=/tmp/u", "-e", f"DSH_HOME={C_HOME}", *envs,
           "-v", f"{wdir}:{C_WORK}", *docker_home_mounts(cfg, prof),
           # 审计 RT-01：覆盖层 c/ 只读；会话 s/ 与存储 t/ 是独立可写卷；宿主 events.jsonl 捕获在容器外
           "-v", f"{os.path.join(sdir, 'c')}:{C_STATE}/c:ro",
           "-v", f"{os.path.join(sdir, 's')}:{C_STATE}/s",
           "-v", f"{os.path.join(sdir, 't')}:{C_STATE}/t",
           "-w", C_WORK, cfg.get("_docker_image", IMAGE)]
    if javascript:
        cmd += ["sh", "-c", 'if [ ! -e node_modules ]; then ln -s /opt/nodekit/node_modules node_modules || exit; fi; exec "$@"', "sh"]
    cmd += ["dsh", "--profile", prof]
    for p in cpatches:
        cmd += ["--patch", p]
    return cmd + ["--json", prompt]


# 本进程实际启动过的评测容器 ID 注册表：退出钩子只清理本进程自己创建的容器，绝不误杀其他进程或无关项目的 wk-* 容器
_CONTAINER_LOCK = threading.Lock()
OWNED_CONTAINERS = set()


def register_container(rid):
    if rid:
        with _CONTAINER_LOCK:
            OWNED_CONTAINERS.add(str(rid))


def unregister_container(rid):
    if rid:
        with _CONTAINER_LOCK:
            OWNED_CONTAINERS.discard(str(rid))


def owned_containers():
    with _CONTAINER_LOCK:
        return sorted(OWNED_CONTAINERS)


def docker_kill(rid):
    docker("kill", f"wk-{rid}", timeout=60)
    unregister_container(rid)
