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
import json, os, re, secrets, shutil, subprocess, sys, tempfile, threading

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
            spec["extra_headers"] = {str(hk): str(hv) for hk, hv in pconf["extra_headers"].items()}
        # 若只覆盖了 api_base_path 而未覆盖 probe_path，OpenAI 兼容探针路径自动跟随
        if pconf.get("api_base_path") is not None and pconf.get("probe_path") is None and spec["protocol"] == "openai":
            spec["probe_path"] = spec["api_base_path"].rstrip("/") + "/chat/completions"
    return spec


def keep_env_keys(cfg=None):
    """返回本次配置中需要保留给 DSH（且免于 leakcheck.scan_env 扫描）的密钥变量名集合。"""
    if not cfg:
        return set(KEEP_ENV)
    return set(KEEP_ENV) | {provider_spec(cfg)["api_key_env"]}


def host_platform(cfg=None):
    """v1.8：记录这次运行在哪个平台上跑（windows / wsl / linux / darwin）。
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
    base = os.path.expanduser(cfg.get("dsh_home") or os.path.join("~", ".local", "share", "wh"))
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
    if not s or not _YAML_SAFE_RX.match(s) or s.startswith((" ", "-", "?")) or s.endswith(" "):
        return "'" + s.replace("'", "''") + "'"
    return s


def patch_texts(paths):
    for path in paths:
        src = path if os.path.isabs(path) else os.path.join(ROOT, path)
        with open(src, encoding="utf-8") as f:
            yield _strip_comments(f.read())


def materialize_patches(cfg, arm, sdir, base_url, sess_dir, store_dir):
    """把覆盖层复制成中性文件名（去掉注释），再加一层“本次运行”覆盖层：模型请求指向记账代理、会话与存储写到本次专属目录。"""
    cdir = os.path.join(sdir, "c"); os.makedirs(cdir, exist_ok=True)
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
    if spec["dsh_adapter"] == "llm-pi-ai":  # v1.3：统一支持 wb / openai / anthropic 通用 provider
        api_base = base_url.rstrip("/") + spec["api_base_path"]
        ymodel = _yval(model)
        open(run, "w", encoding="utf-8").write(
            f"- id: llm-pi-ai\n  config:\n    providers:\n      {spec['provider_id']}:\n"
            f"        displayName: {_yval(spec['display_name'])}\n"
            f"        apiKeyEnv: {spec['api_key_env']}\n        api: {spec['pi_ai_api']}\n"
            f"        baseURL: {api_base}\n        defaultInput: [text]\n        models:\n"
            f"          - id: {ymodel}\n            name: {ymodel}\n            contextWindow: {spec['context_window']}\n"
            f"            maxTokens: {spec['max_tokens']}\n            input: [text]\n"
            f"- id: agent-default-model\n  config:\n    provider: {spec['provider_id']}\n    model: {ymodel}\n"
            f"- id: session-persistence-jsonl\n  config:\n    root: {_yq(sess_dir)}\n"
            f"- id: storage-json\n  config:\n    root: {_yq(store_dir)}\n")
        return out + [run]
    # 官方 DeepSeek 串：显式把 agent-default-model 也写进来，避免 common.patch.yml 里的模型覆盖 config.model
    open(run, "w", encoding="utf-8").write(
        f"- id: llm-deepseek\n  config:\n    baseURL: {base_url}\n"
        f"- id: agent-default-model\n  config:\n    provider: {spec['provider_id']}\n    model: {_yval(model)}\n"
        f"- id: session-persistence-jsonl\n  config:\n    root: {_yq(sess_dir)}\n"
        f"- id: storage-json\n  config:\n    root: {_yq(store_dir)}\n")
    return out + [run]


def base_url(cfg, port, docker):
    # 模型请求先经过本机记账代理：deepseek 走 /anthropic，其余通用路线直连代理根路径
    host = f"px{port}:8080" if docker else f"127.0.0.1:{port}"
    spec = provider_spec(cfg)
    return f"http://{host}{spec['proxy_path_prefix']}"


def clean_env(cfg, home, rx):
    """从当前环境出发：去掉名字或值里带测试关键词的变量、PATH 里带关键词的条目；再加上断网变量和 DSH 运行变量。"""
    spec = provider_spec(cfg)
    active_key = spec["api_key_env"]
    other_keys = (KEEP_ENV - {active_key}) | PRIVATE_STRIP_ENV
    env = {}
    for k, v in os.environ.items():
        if k in other_keys:
            continue  # 隔离非当前路由的 API Key 与私有真值路径，避免串路由或泄题
        if k == active_key:
            env[k] = v; continue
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
    env.update({k: str(v) for k, v in (cfg.get("env") or {}).items()})
    for pk in PRIVATE_STRIP_ENV:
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
    """JS 题：把共享的 jest/babel 挂进工作目录，模型在断网时也能自己跑测试（各臂一样）。"""
    import grade
    dst = os.path.join(wdir, "node_modules")
    if not os.path.exists(dst):
        grade._link_dir(src, dst)
    return dst


def unlink_node_modules(wdir):
    import grade
    p = os.path.join(wdir, "node_modules")
    if os.path.islink(p) or (os.name == "nt" and os.path.isdir(p) and _is_junction(p)):
        grade._unlink_dir(p)


def _is_junction(p):
    try:
        return bool(os.lstat(p).st_file_attributes & 0x400)  # FILE_ATTRIBUTE_REPARSE_POINT
    except Exception:
        return False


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


def docker_start_proxy(port, log_dir, log_name, upstream, inject_usage=False, extra_headers=None, image=None):
    """记账代理容器：同时接入默认网络（出外网）和 internal 网络（给 DSH 容器用，别名 px<端口>）；端口发布到本机，runner 用它打标签。"""
    name = f"wk-px-{port}-{new_id()}"
    hdr_args = ["--headers-json", json.dumps(extra_headers, ensure_ascii=False)] if extra_headers else []
    try:
        docker("run", "-d", "--name", name, *docker_user(), "-p", f"127.0.0.1:{port}:8080",
               "-v", f"{HERE}:/app:ro", "-v", f"{log_dir}:/logs",
               "--entrypoint", "python3", image or IMAGE, "/app/usage_proxy.py", "--port", "8080", "--bind", "0.0.0.0",
               "--log", f"/logs/{log_name}", "--upstream", upstream,
               *(["--inject-usage"] if inject_usage else []), *hdr_args, check=True)
        docker("network", "connect", "--alias", f"px{port}", NET, name, check=True)
    except BaseException:
        try:
            docker_stop_proxy(name)
        except (OSError, subprocess.SubprocessError):
            pass
        raise
    return name


def docker_stop_proxy(name):
    docker("rm", "-f", name)


def docker_cmd(cfg, rid, prof, wdir, sdir, patches, env, prompt, javascript=False):
    """把本机路径换成容器内路径，拼出 docker run 命令。容器内只有：/srv/work（本题）、/srv/h（profile）、/srv/x（本次会话与覆盖层）。"""
    cpatches = [C_STATE + "/c/" + os.path.basename(p) for p in patches]
    active_key = provider_spec(cfg)["api_key_env"]
    envs = []
    # 仅转发当前路由对应的 API Key，既防止容器内 MISSING_CREDENTIAL，也防止串路由
    allow_keys = list(NET_BLOCK_ENV) + [active_key, "DSH_PERMISSION_MODE", "DSH_TELEMETRY_MODE"] + list((cfg.get("env") or {}))
    seen_k = set()
    for k in allow_keys:
        if k in seen_k or k in PRIVATE_STRIP_ENV:
            continue
        seen_k.add(k)
        if k.lower() in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
            continue  # v1.7：容器网络本身是 --internal（真断网）；再塞死代理反而可能把发往 px<端口> 记账代理的请求也带进死代理
        if k == active_key:
            # 优先继承宿主环境中的密钥，不把明文写进 docker 命令行（ps / docker inspect 可见）
            if k in env:
                if os.environ.get(k) == env[k]:
                    envs += ["-e", k]
                else:
                    envs += ["-e", f"{k}={env[k]}"]
            continue
        if k in env:
            envs += ["-e", f"{k}={env[k]}"]
    cmd = ["docker", "run", "--rm", "--name", f"wk-{rid}", "--network", NET, *docker_user(),
           "--tmpfs", "/tmp", "-e", "HOME=/tmp/u", "-e", f"DSH_HOME={C_HOME}", *envs,
           "-v", f"{wdir}:{C_WORK}", "-v", f"{dsh_home(cfg, docker=True)}:{C_HOME}", "-v", f"{sdir}:{C_STATE}",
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
