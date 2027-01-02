#!/usr/bin/env python3
"""DSH-Bench 一键入口。默认双臂示例（Windows / WSL）：

    python bench/bench.py doctor      # 体检后核对 config.json：模型、版本、上游、臂、费用和 final_stage
    python bench/bench.py setup       # 建 profile、装依赖、做预设保真和本机启动验证
    python bench/bench.py smoke --plan       # 不探测上游、不作答、不评分
    python bench/bench.py smoke --max-new 4  # 默认两臂各两题；这一步开始可能收费
    python bench/bench.py stage1 --suite v2-core --plan  # 确认待作答数；确认预算后才去掉 --plan
    python bench/bench.py report --suite v2-core         # 报告沿用开跑时的题单

默认 final_stage=stage1；只有事先选择 stage2 才追加第二段。interim 只做诊断。
pre / calibrate 为可选选题流程，不是固定套件的前置步骤；先用 pre --plan 查看规模。
--max-new 限制新增作答格数，不限制请求次数或账单。各子命令加 --help 查看详情。
"""
import sys

# Do not let an unlisted bench/*.py shadow a stdlib module before checking the kit.
if __name__ == "__main__" and not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):
    sys.path.pop(0)

import argparse, atexit, collections, csv, glob, hashlib, json, math, os, platform, re, shutil, signal, socket, subprocess, threading, time

os.environ.setdefault("PYTHONUTF8", "1")
for _s in (sys.stdout, sys.stderr):  # Windows 控制台默认 GBK：打印 ✔ 之类字符时不崩，最多显示成 ?
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if __name__ == "__main__" and os.path.isfile(os.path.join(ROOT, "distribution.json")):
    import runpy
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        runpy.run_path(os.path.join(HERE, "exchange.py"))["verify"]("test", runtime=True)
    except (OSError, ValueError, TypeError, KeyError) as ex:
        raise SystemExit(f"发行文件校验失败，{ex}") from ex
sys.path.insert(0, HERE)
import external_suite, host_resources, integrity, isolation, leakcheck, outcomes, provenance, run_bench, suites, usage_proxy  # noqa: E402

if not run_bench.TEST_ONLY:
    import grade

TASKS = os.path.join(ROOT, "tasks")
CONFIG = os.path.join(ROOT, "config.json")
OK, BAD, WARN = "✔", "✘", "!"


def cfg_load():
    if not os.path.exists(CONFIG):
        shutil.copy(os.path.join(ROOT, "config.example.json"), CONFIG)
        print(f"{WARN} 没有 config.json，已从 config.example.json 复制一份（默认值通常就能用）。")
    return run_bench.load_cfg(CONFIG)


def tasks_dir_of(cfg=None, a=None):
    """解析本次评测使用的题目根目录：命令行 --suite-dir > config.json["suite_dir"] > 内置 tasks/。"""
    sd = getattr(a, "sub_suite_dir", None) or getattr(a, "suite_dir", None)
    if not sd and isinstance(cfg, dict):
        sd = cfg.get("suite_dir")
    if sd:
        p = os.path.expanduser(str(sd))
        if not os.path.isabs(p):
            base = (cfg or {}).get("_dir") or ROOT
            p = os.path.abspath(os.path.join(base, p))
        if run_bench.TEST_ONLY and is_external_dir(p):
            raise SystemExit("测试包仅支持内置精简题单")
        return p
    return TASKS


def is_external_dir(tdir):
    return os.path.abspath(tdir) != os.path.abspath(TASKS)
def active_arms(cfg, only=None):
    arms = [a for a, v in cfg["arms"].items() if v.get("enabled", True)]
    return [a for a in arms if not only or a in only]


def sh(cmd, timeout=600, env=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError as ex:
        return 127, "", str(ex)
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def port_free(port):
    with socket.socket() as s:
        if os.name == "nt":  # Windows 的 SO_REUSEADDR 会允许“抢占”别人正在监听的端口，检测会误报空闲；改用独占绑定
            s.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
        else:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # 刚跑完留下的 TIME_WAIT 不该算占用
        try:
            s.bind(("127.0.0.1", port)); return True
        except OSError:
            return False


# ---------------------------------------------------------------- 1. doctor
def pool_summary(pool, all_tasks):
    """审计 R-22（下游#18）：候选池、诊断题和独立套件分开统计。"""
    pool_ids = {t["task_id"] for t in pool}
    roles = collections.Counter(t.get("role") or "main" for t in pool)
    rest = collections.Counter((t.get("batch") or "base", t.get("role") or "?") for t in all_tasks if t["task_id"] not in pool_ids)
    parts = "+".join(f"{'主测' if r == 'main' else '候补' if r == 'reserve' else r} {c}" for r, c in sorted(roles.items(), key=lambda kv: kv[0] != "main"))
    labels = {"suite": "套件", "diagnostic": "仅供诊断"}
    extra = "，".join(f"{b} {labels.get(r, r)} {c} 题" for (b, r), c in sorted(rest.items()))
    return (f"候选池 {len(pool)} 题（{parts}）/ 题目目录共 {len(all_tasks)} 题" + (f"（另有 {extra}）" if extra else ""))


def check_version(cfg, version):
    """按完整版本匹配，避免 0.2.1 错配 0.2.10 或 0.2.1-rc.1。"""
    pin = cfg.get("dsh_version_pin")
    if not version or not str(version).strip():
        raise SystemExit("不能确认 DSH 版本；先检查 dsh --version 和 dsh_command")
    if pin:
        import preset_fidelity
        if not isinstance(pin, str) or not (pin == version or pin == preset_fidelity.version_of(version)):
            raise SystemExit(f"DSH 实测版本 {version!r} 与 dsh_version_pin={pin!r} 不符")
    isolation.reasoning_spec(dict(cfg, dsh_version_pin=version))


def validate_launch(cfg):
    """仅做本地校验。不要用 int()/bool() 把拼错的配置静默变成另一项实验。"""
    import analyze
    from urllib.parse import urlsplit

    def number(key, default, lo, hi, *, integer=True):
        v = cfg.get(key, default)
        numeric = type(v) is int or (not integer and type(v) is float and math.isfinite(v))
        if not numeric or not lo <= v <= hi:
            raise SystemExit(f"{key} 需为 {lo}–{hi} 之间的{'整数' if integer else '有限数'}")

    if cfg.get("isolation", "env") not in ("env", "docker"):
        raise SystemExit("isolation 只能是 env 或 docker")
    isolation.home_mount_mode(cfg)
    isolation.dsh_home(cfg, cfg.get("isolation") == "docker")
    if str(cfg.get("grading", "after")).lower() not in ("after", "manual", "inline"):
        raise SystemExit("grading 只能是 after、manual 或 inline")
    arms = cfg.get("arms")
    if not isinstance(arms, dict) or not arms or any(not isinstance(a, dict) or not n.strip() or
            type(a.get("enabled", True)) is not bool for n, a in arms.items()):
        raise SystemExit("arms 需为非空的臂配置；enabled 必须是布尔值")
    if not active_arms(cfg) or (cfg.get("base_arm") or "std") not in arms:
        raise SystemExit("请注册正确的 base_arm 并至少启用一个臂（冻结基线可注册后停用）")
    for name in active_arms(cfg):
        port = arms[name].get("proxy_port")
        if type(port) is not int or not 1 <= port <= 65535:
            raise SystemExit(f"{name}.proxy_port 需为 1–65535 的整数")
    if type(cfg.get("seed")) is not int:
        raise SystemExit("seed 必须是整数")
    for key, default in (("max_parallel", 4), ("slot_shards", 1), ("provider_health_probes", 3),
                         ("provider_fail_threshold", 3), ("pre_repeats", 2)):
        number(key, default, 1, 10000)
    number("proxy_base_port", 8700, 1, 65535)
    number("provider_probe_s", 30, 1, 86400, integer=False)
    if type(cfg.get("host_memory_guard", False)) is not bool:
        raise SystemExit("host_memory_guard 必须是布尔值")
    for key, default in (("host_commit_free_min_mb", 4096), ("host_physical_free_min_mb", 1024)):
        number(key, default, 0, 1048576)
    number("provider_retry", 3, 0, 100)
    number("margin", 5, 0, 100, integer=False)
    number("failure_rate_warn_pp", 10, 0, 100, integer=False)
    if run_bench.TEST_ONLY and (cfg.get("grading") != "manual" or cfg.get("external_grader_cmd")):
        raise SystemExit("测试包只采集答卷，请使用 grading=manual 并移除外部评分命令")
    if cfg.get("grade_time_scale") is not None:
        number("grade_time_scale", 1, .25, 20, integer=False)
    elif not run_bench.TEST_ONLY:
        try:
            grade.time_scale()
        except RuntimeError as ex:
            raise SystemExit(str(ex)) from ex
    cmd = cfg.get("dsh_command")
    if cmd is not None and (not isinstance(cmd, list) or not cmd or any(not isinstance(k, str) or not k for k in cmd)):
        raise SystemExit("dsh_command 必须是非空字符串数组或 null")
    stages = cfg.get("stages", {})
    end = cfg.get("final_stage")
    if not isinstance(stages, dict) or (end is not None and (end not in ("stage1", "stage2") or end not in stages)):
        raise SystemExit("final_stage 必须对应已配置的 stage1 或 stage2")
    layouts = {}
    for name, st in stages.items():
        if name not in ("stage1", "stage2") or not isinstance(st, dict):
            raise SystemExit(f"无效的阶段配置：{name}")
        names = st.get("arms", list(arms))
        if (not isinstance(names, list) or not names or any(not isinstance(n, str) or n not in arms for n in names)
                or len(set(names)) != len(names)):
            raise SystemExit(f"{name}.arms 必须是非空、已注册、不重复的臂名列表")
        lo, hi, slots = st.get("rep_from"), st.get("rep_to"), st.get("slots_per_arm", 1)
        if (any(type(n) is not int for n in (lo, hi, slots)) or not 0 <= lo < hi or slots < 1):
            raise SystemExit(f"{name} 遍次范围或 slots_per_arm 无效")
        if end == "stage2":
            # split_reps 每个槽至少分一遍。续跑对比的也是实际槽数。
            actual = min(slots, hi - lo)
            for arm in active_arms(cfg, names):
                if arm in layouts and layouts[arm] != actual:
                    raise SystemExit(f"{arm} 跨阶段实际槽数不同（{layouts[arm]} 和 {actual}）。"
                                     "请在开跑前核对各阶段的遍数和 slots_per_arm。")
                layouts[arm] = actual
    spec = isolation.provider_spec(cfg)
    url = urlsplit(cfg.get("upstream") or spec["default_upstream"])
    if url.scheme not in ("http", "https") or not url.hostname or url.port == 0:
        raise SystemExit("upstream 需为有效的 http(s) 地址")
    isolation.reasoning_spec(cfg)
    analyze.load_price(CONFIG)


def cmd_doctor(a):
    cfg = cfg_load(); bad = 0
    validate_launch(cfg)

    def row(ok, what, hint=""):
        nonlocal bad
        mark = OK if ok is True else (WARN if ok is None else BAD)
        bad += ok is False
        print(f" {mark} {what}" + (f"\n     → {hint}" if hint and ok is not True else ""))

    print("== 环境体检 ==")
    # v1.0.0：把基准自身的版本打出来，报告里对不上版本时一眼能看出来。
    try:
        _ver = open(os.path.join(HERE, "..", "VERSION"), encoding="utf-8").read().strip()
    except OSError:
        _ver = "unknown"
    print(f" DSH-Bench 版本：{_ver}")
    row(sys.version_info >= (3, 9), f"Python {platform.python_version()}", "需要 Python 3.9 或更新")
    # 平台是实验条件。桌面端（Windows）与 WSL 的编程题得分常有差距，主要来自 agent 手边的工具链
    # （有没有 python/pytest/node/git、默认 shell、默认编码），所以这里用“清洗后的评测环境”实际探一遍。
    host = isolation.host_platform(cfg)
    row(True, f"运行平台：{host}" if run_bench.TEST_ONLY else
        f"运行平台：{host}（写进每条结果的 host 字段；不同平台的结果请分开出报告：report --platform {host}）")
    env = None
    try:
        env = isolation.clean_env(cfg, isolation.dsh_home(cfg), leakcheck.RX)
        for name, cmd in (("python", ["python", "--version"]), ("pytest", ["python", "-m", "pytest", "--version"]),
                          ("node", ["node", "--version"]), ("git", ["git", "--version"])):
            exe = shutil.which(cmd[0], path=env.get("PATH") or env.get("Path"))
            okv = False
            if exe:
                try:
                    okv = subprocess.run([exe] + cmd[1:], env=env, capture_output=True, timeout=30).returncode == 0
                except Exception:
                    okv = False
            row(okv or None, f"被测 agent 能用 {name}（评测环境的 PATH 里）",
                "agent 自己跑测试要用到；缺了编程题会系统性偏低。各臂一样缺，所以不影响公平，但会压低区分度，并让平台之间不可比")
    except Exception as ex:
        row(None, f"没能探测 agent 工具链：{ex!r}"[:120])
    for mod, why in (("openpyxl", "表格题判分"), ("pytest", "Python 编程题判分"),
                     ("yaml", "预设保真检查（pyyaml）"), ("matplotlib", "评分卡画图（可选）")):
        if run_bench.TEST_ONLY and mod == "matplotlib":
            continue
        try:
            __import__(mod); row(True, f"Python 包 {mod}")
        except ImportError:
            row(None if mod == "matplotlib" else False, f"缺 Python 包 {mod}（{why}）", "pip install -r requirements.txt")
    rc, out, _ = sh([shutil.which("node") or "node", "--version"])
    row(rc == 0, f"Node.js {out.strip()}", "安装 Node.js 20+（JS 编程题判分、DSH 本身都需要）")
    row(shutil.which("npm") is not None, "npm", "随 Node.js 一起安装")
    try:
        dsh = run_bench.resolve_dsh(cfg); rc, out, err = sh(dsh + ["--version"], timeout=120, env=env)
        ver = (out or err).strip().splitlines()[-1] if (out or err).strip() else "?"
        row(rc == 0, f"dsh {ver}  （命令：{' '.join(dsh)}）", "npm i -g @deepseek-ai/dsh")
        if rc == 0:
            import preset_fidelity
            check_version(cfg, (out or err).strip())
            # npm 版 RC2 的 plugin add 在 setup 清洗后的 PATH 中查找 pnpm。
            if (cfg.get("isolation") != "docker" and preset_fidelity.version_of(ver) == preset_fidelity.RC2
                    and any(cfg["arms"][arm].get("plugins") for arm in active_arms(cfg))):
                path = (env or {}).get("PATH") or (env or {}).get("Path") or ""
                row(shutil.which("pnpm", path=path) is not None, "RC2 插件安装可用 pnpm",
                    "请在评测环境的 PATH 中提供 pnpm，见 docs/flash-rc2.md。")
    except SystemExit as ex:
        row(False, "dsh", str(ex))
    spec = isolation.provider_spec(cfg)
    key_env = spec["api_key_env"]
    has_key = bool(os.environ.get(key_env)) or any(
        key_env in isolation.load_credentials(d, include_deepseek=(key_env == "DEEPSEEK_API_KEY"), extra_keys=(key_env,))
        for d in (os.path.expanduser(os.environ.get("DSH_HOME", "~/.dsh")), isolation.dsh_home(cfg, cfg.get("isolation") == "docker"))
    )
    row(True if has_key else None, f"模型凭据 {key_env}（provider={spec['kind']}，环境变量或 DSH_HOME/.credentials.yaml / .env）",
        f"作答前请设置环境变量 {key_env}" if run_bench.TEST_ONLY else
        f"没找到也可能存在网页设置里；smoke 步骤会实际验证。设置方法：环境变量 {key_env}=...")
    soff = shutil.which("soffice") or shutil.which("libreoffice")
    row(True if soff else None, "LibreOffice（可选：表格题里 agent 只写公式没存结果时用来重算）", "不装也能跑；题面已要求写数值")
    ports = [cfg["arms"][arm]["proxy_port"] for arm in active_arms(cfg)]
    busy = [p for p in ports if not port_free(p)]
    row(not busy, f"记账代理端口 {ports} 空闲", f"被占用：{busy}，改 config.json 里的 proxy_port")
    iso = cfg.get("isolation", "env")
    if iso == "docker":
        rc, out, err = sh(["docker", "version", "--format", "{{.Server.Version}}"], timeout=60)
        row(rc == 0, f"隔离模式 docker（Docker {out.strip() or '?'}）", "安装并启动 Docker Desktop / Docker Engine；或把 isolation 改回 env")
    else:
        row(None, "隔离模式 env（软隔离 + 断网变量）。更严格：装 Docker 后把 config.json 的 isolation 改成 docker", "")
    # 审计 R-17（下游#3）：包根目录名（dsh-bench-v1.3.0 之类）命中测试关键词**不会**拦运行——覆盖层在启动前复制成
    # <state_root>/<ID>/c/N.yml 中性副本，启动前自检扫的是副本和 argv，从不扫包根目录（旧版 doctor 里“包目录名会让每次运行被拦”的提示是错的）。
    # 真正会拦的是下面逐项列出的运行路径；包内 venv 则会被剥出 agent 的 PATH。
    rootbad = []
    for p in (ROOT, os.path.join(ROOT, "overlays")):
        m = leakcheck.RX.search(os.path.abspath(p))
        if m:
            rootbad.append(f"{p}（命中“{m.group(0)}”）")
    row(None if rootbad else True, "测试包自身的绝对路径不含测试关键词",
        "包根目录名只是提示，不会单独拦运行：覆盖层启动前会复制成中性副本，启动前自检不扫包根目录。" + "；".join(rootbad) +
        "。但下面几项（work_root/state_root/dsh_home/dsh 命令）若放在这个包目录下面，开跑前 run_precheck 会直接拒绝；包内的 venv 也会被剥出 agent 的 PATH")
    try:
        _dsh_cmd = run_bench.resolve_dsh(cfg) if cfg.get("isolation", "env") != "docker" else None
    except SystemExit:
        _dsh_cmd = None
    hz = isolation.path_hazards(cfg, leakcheck.RX, _dsh_cmd, ROOT)
    for name in ("work_root", "state_root", "dsh_home", "dsh 启动程序", "dsh 命令参数"):
        mine = [h for h in hz if h[1] == name]
        if name in ("dsh 命令参数", "dsh 启动程序") and not mine:
            continue
        if not mine:
            row(True, f"{name} 路径中性、不在测试包目录下")
            continue
        for level, _n, path, why in mine:
            where = {"work_root": "它就是 agent 的工作目录（启动前自检扫这个路径）",
                     "state_root": "会话/存储目录写进本次运行覆盖层（启动前自检扫覆盖层）",
                     "dsh_home": "它会作为 DSH_HOME 环境变量交给 agent（启动前自检扫环境变量）",
                     "dsh 命令参数": "它会出现在启动命令行里（启动前自检扫 argv；常见是 dsh_command 里的入口 JS）",
                     "dsh 启动程序": "它会出现在启动命令行里（启动前自检扫 argv）"}[name]
            row(False, f"{name}={path}",
                f"{why}；{where}。开跑前 run_precheck 会直接拒绝；改成中性路径，例如 /home/<you>/e1/{name.split()[0]} 或 D:\\E1\\{name.split()[0]}"
                + ("；dsh 入口请用 npm 全局安装的那份，不要放进测试包" if name.startswith("dsh") else ""))
    stripped = isolation.stripped_path_entries(leakcheck.RX)
    with_py = [x for x in stripped if any(os.path.isfile(os.path.join(x, n)) for n in
                                           ("python", "python3", "python.exe", "pytest", "pytest.exe", "node", "node.exe"))]
    if with_py:
        row(None, f"PATH 里有 {len(with_py)} 个目录会被剥掉（路径命中测试关键词）：{'；'.join(with_py[:3])}",
            "agent 的环境里看不到这些目录（常见是建在测试包里的 .venv/bin 或 .venv\\Scripts），里面的 python/pytest/node 对 agent 不可用，"
            "编程题会系统性偏低。把 venv 建到中性路径（例如 D:\\E1\\venv、~/e1/venv），或者给测试包换一个中性目录名")
    tdir = tasks_dir_of(cfg, a)
    if run_bench.TEST_ONLY:
        row(True, f"精简测试包已核验，共 {len(run_bench.load_tasks(TASKS, 'all'))} 题，评分材料独立存放")
    elif is_external_dir(tdir):
        ext = external_suite.summarize_dir(tdir, grader_cmd=cfg.get("external_grader_cmd"))
        row(ext["n_tasks"] > 0, f"外部套件目录：{ext['name']}（{ext['n_tasks']} 题，layouts={ext['layouts']}，graders={ext['graders']}）",
            "检查 --suite-dir 路径下是否包含标准 task.json 或 task_manifest.json + inputs/")
    else:
        plain = glob.glob(os.path.join(TASKS, "*", "hidden"))   # 明文答案不能随包发出去
        hint = "" if not plain else (
            f"发现 {len(plain)} 个明文 hidden/ 目录（例如 {os.path.relpath(plain[0], ROOT)}）："
            "说明跑过 answers.unpack 但没 pack 回去，答案会随包泄露。修：python bench/answers.py pack tasks")
        row(not plain, "答案以打包形式存放（tasks/_answers.bin）", hint)
        pool = run_bench.load_tasks(TASKS, "pool")
        n = len(pool)
        row(n > 0 and os.path.exists(os.path.join(TASKS, "_answers.bin")),
            f"题目目录：{pool_summary(pool, run_bench.load_tasks(TASKS, 'all'))}，答案包就位")
        gp = glob.glob(os.path.join(TASKS, "know-gpqa-*"))
        row(True if gp else None, f"GPQA 题 {len(gp)} 道", "可选：设置 HF_TOKEN 后运行 python bench/bench.py gpqa（数据集需先在 HF 网页同意条款）")
    print("\n" + ("体检通过。下一步：python bench/bench.py setup" if not bad else f"有 {bad} 项必须先解决。"))
    return 1 if bad else 0


# ---------------------------------------------------------------- 2. setup
def profiles_of(cfg):
    """profile → 插件列表。profile 名是 setup 随机生成的中性名字（p + 6 位十六进制），映射存在 runs/_setup/profiles.json。"""
    m = isolation.assign_profiles(cfg); out = {}
    for arm in active_arms(cfg):
        prof = cfg["arms"][arm].get("profile") or m[arm]
        prev = out.setdefault(prof, cfg["arms"][arm].get("plugins", []))
        if prev != cfg["arms"][arm].get("plugins", []):
            raise SystemExit(f"profile {prof} 被两个臂用但插件不同，请改名")
    return out


def dump_config(cfg, arm, sdir):
    """合成配置（不启动）：用和正式跑完全相同的覆盖层组合。"""
    docker = cfg.get("isolation", "env") == "docker"; port = cfg["arms"][arm]["proxy_port"]
    prof = isolation.profile_of(cfg, arm)
    base = isolation.base_url(cfg, port, docker)
    if docker:
        patches = isolation.materialize_patches(cfg, arm, sdir, base, isolation.C_STATE + "/s", isolation.C_STATE + "/t")
        env = isolation.clean_env(cfg, isolation.C_HOME, leakcheck.RX)
        cmd = isolation.docker_cmd(cfg, "dump-" + arm, prof, sdir, sdir, patches, env, "x",
                                   net="none")[:-2] + ["--dump-config"]
        return sh(cmd, timeout=300, env=isolation.docker_cli_env(cfg, env))  # 密钥只在 docker CLI 环境里（审计 R-14）
    patches = isolation.materialize_patches(cfg, arm, sdir, base, os.path.join(sdir, "s"), os.path.join(sdir, "t"))
    cmd = run_bench.resolve_dsh(cfg) + ["--profile", prof] + sum((["--patch", p] for p in patches), []) + ["--dump-config"]
    return sh(cmd, timeout=300, env=isolation.clean_env(cfg, isolation.dsh_home(cfg), leakcheck.RX))


def ptc_on(text):
    """金丝雀与预设保真检查按同一套工具入口判断。"""
    import preset_fidelity
    return preset_fidelity.ptc_on(text)


def canary(cfg, arm, text, profile_pkg=""):
    """合成配置金丝雀：确认每个臂真的是我们以为的那个样子（插件仓库踩过“覆盖层被静默忽略、两臂一模一样”的坑）。

    除了“有没有规则 / 有没有 PTC / 有没有插件”，还要查**参数指纹**——预设之间的差别有一半在压缩阈值、
    结果裁剪、搜索抽样这类参数上；只查规则文本会把“只对齐了规则”的臂当成对齐。
    expect.marker + expect.rules 定规则；expect.mustHave / expect.mustNot 逐行（row id → 必需/禁止出现的子串）。"""
    v = cfg["arms"][arm]; ex = v.get("expect", {}); checks = []
    marker = ex.get("marker"); want_rules = ex.get("rules", 0)
    import preset_fidelity
    try:
        disabled_tools = preset_fidelity.common_disabled_tools(cfg)
        rows = preset_fidelity.split_rows(text, unique={"system-prompt", "tool-web", *preset_fidelity.REGISTRIES, *disabled_tools})
        suffix = preset_fidelity.active_persona(rows)
    except ValueError as exc:
        return [(False, str(exc))]
    if "tool-web" in rows:
        disabled_tools.add("tool-web")
    for rid in sorted(disabled_tools):
        disabled = preset_fidelity.parse_entry(rows.get(rid, [])).get("disabled")
        checks.append((disabled is True, f"离线评测要求停用 {rid}"))
    markers = [m for m in preset_fidelity.RULE_MARKERS if m in suffix]
    numbers = preset_fidelity.rule_numbers(suffix)
    n_rules = len(numbers)
    if want_rules:
        ordered = all(s == str(i) for i, s in enumerate(numbers, 1))
        ok = markers == [marker] and n_rules == want_rules and ordered
        checks.append((ok, f"规则「{marker}」应有 {want_rules} 条（实际 {n_rules} 条，"
                           f"标记 {', '.join(markers) or '无'}{'，编号不连续' if not ordered else ''}）"))
    else:
        checks.append((not markers and not numbers, f"不应有任何 persona 规则（实际 {n_rules} 条，标记 {', '.join(markers) or '无'}）"))
    if "ptc" in ex:
        checks.append((ptc_on(text) == bool(ex["ptc"]), "工具面是 PTC（关原生执行器、开 PTC 执行器）"
                       if ex["ptc"] else "工具面不是 PTC（原生执行器）"))
    for rid, needle in (ex.get("mustHave") or {}).items():
        b = "\n".join(rows.get(rid, []))
        checks.append((bool(b) and needle in b, f"{rid} 应有「{needle}」"))
    for rid, needle in (ex.get("mustNot") or {}).items():
        b = "\n".join(rows[rid]) if rid in rows else None
        # mustNot 是「这一行不该带这个参数」：行本身不存在 = 这个参数确实没配，合规。
        # 「整行被漏掉」由 mustHave 与 preset_fidelity 兜（它们 fail-closed）；在这里判失败会误伤
        # 精简配置（演练实测：mock 的合成配置里没有 compaction-basic 行）。
        checks.append((b is None or needle not in b, f"{rid} 不应有「{needle}」"
                        + ("" if b is not None else "（该行不存在）")))
    port = v["proxy_port"]
    checks.append((f"127.0.0.1:{port}" in text or f"px{port}:8080" in text, f"模型请求指向记账代理 :{port}"))
    return checks


PROBE_BAD = ("invalid config", "startup failed", "did not activate", "patch: entry", "not found")


def boot_probe(cfg, arm, sdir):
    """dump 不校验参数取值。启动真实 CLI，验证它能把指定模型的请求发到临时本机端点。"""
    import launch_probe
    docker = cfg.get("isolation", "env") == "docker"
    prof = isolation.profile_of(cfg, arm)
    env = isolation.clean_env(cfg, isolation.dsh_home(cfg, docker), leakcheck.RX)
    env[isolation.provider_spec(cfg)["api_key_env"]] = "sk-local-probe-only"
    shell = cfg["arms"][arm].get("expect", {}).get("ptcShell")
    if shell is not None:
        if shell not in ("pwsh", "fl_bash", "bash"):
            return False, "ptcShell 需指定 pwsh、fl_bash 或 bash"
        if docker:
            return False, "ptcShell 验证需要 env 模式下的本机启动探针"
    if docker:
        # 容器的回环与宿主隔离，不为探针开放容器网络。
        base = isolation.base_url(cfg, 1, False)
        state = isolation.C_STATE
        patches = isolation.materialize_patches(cfg, arm, sdir, base, state + "/s", state + "/t")
        cmd = isolation.docker_cmd(cfg, "probe-" + isolation.new_id(), prof, sdir, sdir, patches, env, "ok", net="none")
        rc, out, err = sh(cmd, timeout=180, env=isolation.docker_cli_env(cfg, env))
    else:
        with launch_probe.endpoint(cfg, shell=shell) as (base, prompt, marker, received):
            patches = isolation.materialize_patches(cfg, arm, sdir, base, os.path.join(sdir, "s"), os.path.join(sdir, "t"))
            cmd = (run_bench.resolve_dsh(cfg) + ["--profile", prof]
                   + sum((["--patch", p] for p in patches), []) + ["--json", prompt])
            rc, out, err = sh(cmd, timeout=180, env=env)
    if rc in (124, 125, 126, 127) or rc < 0:
        return False, f"启动探针超时或未能启动（退出码 {rc}）"
    blob = (err or "") + "\n" + (out or "")
    bad = [k for k in (*PROBE_BAD, "validationerror") if k in blob.lower()]
    if bad:
        first = next((l.strip() for l in blob.splitlines() if any(k in l.lower() for k in bad)), "")
        return False, f"启动失败（{', '.join(bad)}）：{first[:300]}"
    if not docker:
        if getattr(received, "web_exposed", False):
            return False, "tool-web 应停用，但离线启动请求仍声明 web_search 或 web_fetch，请核对工具配置"
        if rc == 1 and received.is_set() and marker in blob:
            verified = f"（run_code / {shell}）" if shell else ""
            return True, f"已核实本机模型请求与离线响应{verified}，未转发上游"
        if shell and not received.is_set():
            return False, f"未确认 run_code 及其独占 Shell {shell}，请检查平台、插件和覆盖层"
        return False, f"未确认本机模型请求及响应（退出码 {rc}，匹配请求：{received.is_set()}），请检查适配器、模型和路径"
    if rc == 1 and (launch_probe.docker_transport_error(out) or re.search(
            r"refused|econnrefused|fetch failed|connect(?:ion)? (?:error|failed)|cannot connect|拒绝连接|无法连接|10061", blob, re.I)):
        return True, "容器断网启动已返回连接错误（未核实本机回包）"
    return False, f"探针没有观察到预期的容器离线连接失败（退出码 {rc}）"


def copy_credentials(home):
    """专用 DSH_HOME：把你平时 DSH 里保存的 API Key 文件复制过来（只复制凭据，不复制会话、技能、设置）。"""
    src = os.path.expanduser(os.environ.get("DSH_HOME", "~/.dsh"))
    for f in (".credentials.yaml", ".env"):
        if os.path.exists(os.path.join(src, f)) and not os.path.exists(os.path.join(home, f)):
            shutil.copy2(os.path.join(src, f), os.path.join(home, f))


def _npm_timeout():
    try:
        return max(30, int(os.environ.get("DSHB_NPM_TIMEOUT") or 900))
    except ValueError:
        return 900


def preinstall_js(pkg_json, heartbeat=15.0, timeout=None, npm=None, kit=None):
    """审计 R-23（下游#19）：setup 装 jest/babel（三百多个包，冷启动约 5 分钟）原来一声不吭，
    超过 300 s 还会抛一个没人接的异常把 setup 带崩。现在：分阶段打印进度 + 每 heartbeat 秒一行心跳，
    超时可用 DSHB_NPM_TIMEOUT 调（默认 900 s），失败时给出提示并跳过预装，不让 setup 崩。返回 True/False。"""
    timeout = timeout or _npm_timeout()
    explicit = kit is not None  # 测试/调用方指定目录：照常安装
    env_kit = os.environ.get("DSHB_NODEKIT")
    kit = kit or env_kit or os.path.join(os.path.expanduser("~"), ".cache", "nodekit")
    jest = os.path.join(kit, "node_modules", "jest", "bin", "jest.js")
    if os.path.isfile(jest):
        print(f" {OK} 已就位：{kit}")
        return True
    if env_kit and not explicit:
        print(f" {BAD} DSHB_NODEKIT={kit} 里没有 jest（{jest}）：请先在那里装好，或去掉这个变量")
        return False
    npm = npm or shutil.which("npm") or "npm"
    npm_cmd = list(npm) if isinstance(npm, (list, tuple)) else [npm]
    try:
        os.makedirs(kit, exist_ok=True)
        shutil.copy2(pkg_json, os.path.join(kit, "package.json"))
    except OSError as ex:
        print(f" {BAD} 准备 {kit} 失败：{ex}；跳过 JS 预装（JS 题判分时会再试一次）")
        return False
    print(f" [1/3] 在 {kit} 执行 npm install（约 300+ 个包，冷启动常见 3~6 分钟；上限 {timeout} s，可用 DSHB_NPM_TIMEOUT 调）")
    t0 = time.monotonic()
    log_path = os.path.join(kit, "npm-install.log")
    try:
        with open(log_path, "wb") as lf:
            proc = subprocess.Popen(npm_cmd + ["install", "--prefer-offline", "--no-audit", "--no-fund", "--loglevel=http"],
                                    cwd=kit, stdout=lf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                    **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                                       else {"start_new_session": True}))  # 超时要整棵树一起杀，不能杀到自己
            while True:
                try:
                    rc = proc.wait(timeout=max(0.1, min(heartbeat, timeout - (time.monotonic() - t0) + 0.1)))
                    break
                except subprocess.TimeoutExpired:
                    el = time.monotonic() - t0
                    nm = os.path.join(kit, "node_modules")
                    try:
                        npk = len([d for d in os.listdir(nm) if not d.startswith(".")]) if os.path.isdir(nm) else 0
                    except OSError:
                        npk = 0
                    print(f"     … 仍在安装（已 {el:.0f} s，node_modules 下 {npk} 项；日志 {log_path}）", flush=True)
                    if el >= timeout:
                        run_bench.kill_tree(proc)
                        proc.wait()
                        print(f" {BAD} npm install 超过 {timeout} s 没装完，已停止。离线机器请先在有网环境装一次，"
                              "或调大 DSHB_NPM_TIMEOUT 再跑 setup；现在跳过 JS 预装（不影响其它题）")
                        return False
    except OSError as ex:
        print(f" {BAD} 启动 npm 失败：{ex}；跳过 JS 预装")
        return False
    print(f" [2/3] npm install 结束（{time.monotonic() - t0:.0f} s，退出码 {rc}）")
    try:
        if not os.path.isfile(jest):
            raise RuntimeError(f"npm install 之后仍找不到 {jest}")
        if not explicit:
            grade.js_cache(pkg_json)  # 判分侧用的就是这一份，再核对一次
    except Exception as ex:
        print(f" {BAD} [3/3] 核对失败：{ex}；跳过 JS 预装（npm 日志 {log_path}）")
        return False
    print(f" {OK} [3/3] jest 就位")
    return True



def verified_path(experiment_id):
    return os.path.join(ROOT, "runs", "_setup", f"verified_{experiment_id}.json")


def begin_setup(out):
    """先切换共享 profile 的验证批次。即使中断在建 profile 之前，旧通行证也不再有效。"""
    path = os.path.join(out, "setup.id")
    generation = isolation.new_id()
    with open(path + ".tmp", "w", encoding="ascii") as f:
        f.write(generation)
    os.replace(path + ".tmp", path)
    return generation


def _profile_for_arm(cfg, arm):
    try:
        return isolation.profile_of(cfg, arm)
    except (SystemExit, KeyError):
        return cfg["arms"][arm].get("profile")


def setup_binding(cfg):
    """审计 RT-03/RT-10：setup 通行证要绑定的全部实际内容（每次 check_verified 都重算）。
    - 题集摘要：全部题的 (task_id, task_sha)，含外部套件 inputs/workspace 全部输入文件；
    - 放行表 bench/fidelity_allow.yml 内容哈希；
    - 每臂已安装插件/预设实际内容哈希（profile 内容树）；
    - 各启用臂 expect 策略。"""
    tdir = tasks_dir_of(cfg)
    suite = provenance.suite_digest(tdir, cfg.get("external_grader_cmd"))
    profiles = {}
    for arm in active_arms(cfg):
        prof = _profile_for_arm(cfg, arm)
        try:
            profiles[arm] = provenance.profile_content_digest(provenance.profile_dir(cfg, {"profile": prof}))
        except OSError as ex:
            profiles[arm] = {"error": repr(ex)[:120]}
        if str(cfg["arms"][arm].get("preset", "")).startswith("flash-"):
            # A revised translation policy requires fresh setup, not a new paid run.
            import preset_fidelity
            profiles[arm]["compaction_policy"] = provenance.file_digest(preset_fidelity.FLASH_COMPACTION)
            if preset_fidelity.uses_flash_bundle(cfg["arms"][arm]):
                spec = cfg["arms"][arm]
                profiles[arm]["flash_patch_policy"] = preset_fidelity.flash_bundle_pins(spec)
                source_file = preset_fidelity.find_preset_file(spec["preset"], cfg, arm)
                if source_file:
                    patch = os.path.join(os.path.dirname(os.path.dirname(source_file)), "cordis.patch.yml")
                    with open(patch, encoding="utf-8") as f:
                        profiles[arm]["flash_bundle_patch"] = hashlib.sha256(f.read().encode("utf-8")).hexdigest()
    source = None
    if cfg.get("isolation") != "docker" and any(cfg["arms"][a].get("preset") for a in active_arms(cfg)):
        web = os.path.join(isolation.dsh_home(cfg), "profiles", "web")
        source = [os.path.abspath(web), provenance.profile_content_digest(web)]
    return {"suite_dir": os.path.abspath(tdir), "suite_digest": suite, "preset_source": source,
            "docker_home_mount": isolation.home_mount_mode(cfg) if cfg.get("isolation") == "docker" else None,
            "allow_sha256": provenance.fidelity_allow_digest(), "profile_content": profiles,
            "expect": {arm: cfg["arms"][arm].get("expect", {}) for arm in active_arms(cfg)}}


def _policy_from_binding(b):
    # v4 允许自定义公共覆盖层启用 Web。即使只有原生 PTC 臂，也必须重新核验。
    return provenance.digest(["local-probe-v5", b["expect"], {
        "suite_digest": b["suite_digest"], "allow_sha256": b["allow_sha256"],
        "profile_content": b["profile_content"], "docker_home_mount": b["docker_home_mount"],
        "preset_source": b["preset_source"]}])


def setup_policy(cfg):
    return _policy_from_binding(setup_binding(cfg))


def write_verified(cfg, out, info):
    """审计 R-05：setup 全绿时按实验 id 落一个通行证；之后 smoke/pre/stage 只认这个实验 id 的通行证。
    setup 之后改了覆盖层/插件/DSH 版本，实验 id 就变了，通行证自然失效，必须重新 setup（或显式 --unverified）。"""
    exp = run_bench.prepare_experiment(cfg)["_experiment"]
    dumps = {}
    for arm in active_arms(cfg):
        fp = os.path.join(out, f"{arm}.dump.txt")
        if os.path.isfile(fp):
            dumps[arm] = provenance.file_digest(fp)
    check_version(cfg, exp.get("dsh_version"))
    if exp["dsh_version"] != info.get("dsh_version", "")[:240] or set(dumps) != set(active_arms(cfg)):
        raise SystemExit("setup 的 DSH 版本发生变化或合成配置不完整")
    preset_digest = None
    if cfg.get("isolation") != "docker" and any(cfg["arms"][a].get("preset") for a in active_arms(cfg)):
        import preset_fidelity
        preset_digest = preset_fidelity.live_preset_digest(cfg, active_arms(cfg))
    binding = setup_binding(cfg)
    rec = {"experiment_id": exp["id"], "ts": time.time(), "dsh_version": exp["dsh_version"],
           "policy": _policy_from_binding(binding), "host": isolation.host_platform(cfg),
           # 审计 RT-03/RT-10：绑定题集/放行表/已安装插件与实测内置预设/出厂配置，任何一项变化都使通行证失效
           "docker_home_mount": binding["docker_home_mount"],
           "preset_dump_digest": preset_digest,
           "suite_digest": binding["suite_digest"], "suite_dir": binding["suite_dir"],
           "allow_sha256": binding["allow_sha256"], "profile_content": binding["profile_content"],
           "setup_id": info.get("setup_id") or begin_setup(out),
           "dump_sha256": dumps, "fidelity": info.get("fidelity", {})}
    path = verified_path(exp["id"])
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(rec, f, ensure_ascii=False, indent=1)
    os.replace(path + ".tmp", path)
    return path


def check_verified(cfg):
    """run_slots 里调用：命令行入口（smoke/pre/stage）要求本实验 id 有 setup 通行证，除非显式 --unverified。"""
    if not cfg.get("_require_verified"):
        return True
    exp = (cfg.get("_experiment") or {}).get("id")
    if cfg.get("_unverified"):
        print(f" {WARN} --unverified：实验 {exp} 没有 setup 全绿的记录（金丝雀/保真/启动探针没过或没跑），"
              "照样开跑；每条记录都会带 unverified=true，报告头会标出来")
        return True
    if exp and os.path.isfile(verified_path(exp)):
        path = verified_path(exp)
        try:
            with open(path, encoding="utf-8") as f:
                rec = json.load(f)
            if not isinstance(rec, dict):
                raise ValueError("记录不是 JSON 对象")
            dumps = rec.get("dump_sha256")
            with open(os.path.join(os.path.dirname(path), "setup.id"), encoding="ascii") as f:
                generation = f.read().strip()
            binding = setup_binding(cfg)
            fidelity = rec.get("fidelity") or {}
            fid_bad = [arm for arm, v in fidelity.items() if isinstance(v, dict) and v.get("rc") not in (0, None)
                       and not v.get("skipped")]
            local_ok = (generation and rec.get("setup_id") == generation
                        and rec.get("experiment_id") == exp and rec.get("policy") == _policy_from_binding(binding)
                        and rec.get("suite_digest") == binding["suite_digest"]
                        and rec.get("allow_sha256") == binding["allow_sha256"]
                        and rec.get("profile_content") == binding["profile_content"]
                        and not fid_bad
                        and rec.get("host") == isolation.host_platform(cfg)
                        and rec.get("dsh_version") == cfg["_experiment"]["dsh_version"]
                        and set(dumps) == set(active_arms(cfg))
                        and all(provenance.file_digest(os.path.join(os.path.dirname(path), f"{arm}.dump.txt")) == sha
                                for arm, sha in dumps.items()))
            if local_ok:
                want_preset_digest = None
                if cfg.get("isolation") != "docker" and any(cfg["arms"][a].get("preset") for a in active_arms(cfg)):
                    import preset_fidelity
                    want_preset_digest = preset_fidelity.live_preset_digest(cfg, active_arms(cfg))
                if rec.get("preset_dump_digest") == want_preset_digest:
                    return True
            print(f" {WARN} setup 记录无效，或题集/题面指纹/放行表/已安装插件/内置预设/配置/平台已变化，请重新 setup。")
        except (Exception, SystemExit) as ex:
            print(f" {WARN} setup 记录无效或无法重算（{ex}），请重新 setup。")
    print(f" {BAD} 实验 {exp} 没有 setup 全绿的记录（runs/_setup/verified_{exp}.json）：金丝雀、预设保真、启动探针"
          "要么没跑、要么有 ✘，要么 setup 之后改过覆盖层/插件/DSH 版本。先跑 python bench/bench.py setup 并修到全绿；"
          "确实要跳过（例如 docker 模式下做不了保真）请加 --unverified，结果会被标注")
    return False


def cmd_setup(a):
    cfg = cfg_load()
    validate_launch(cfg)
    docker = cfg.get("isolation", "env") == "docker"
    writable = docker and isolation.home_mount_mode(cfg) == "rw"
    if writable:
        if not getattr(a, "unverified", False):
            raise SystemExit("可写 profile 仅供诊断，请改回 profile-ro 或使用 setup --unverified")
        cfg = dict(cfg, _unverified=True)
        print(f" {WARN} 当前 profile 可写。仅供诊断，本次 setup 不发通行证。")
    out = os.path.join(ROOT, "runs", "_setup"); os.makedirs(out, exist_ok=True)
    info = {"setup_id": begin_setup(out), "isolation": "docker" if docker else "env", "profiles": {}, "arms": {}}
    home = isolation.dsh_home(cfg, docker); os.makedirs(home, exist_ok=True)
    print(f"隔离模式：{info['isolation']}；专用 DSH_HOME：{home}")
    if docker:
        print("== 构建镜像、创建 internal 网络（第一次要几分钟）"); isolation.docker_build(cfg)
        rc, ver, err = sh(["docker", "run", "--rm", isolation.IMAGE, "dsh", "--version"])
    else:
        copy_credentials(home); dsh = run_bench.resolve_dsh(cfg)
        env = isolation.clean_env(cfg, home, leakcheck.RX)
        for k in isolation.NET_BLOCK_ENV:  # 建 profile、装插件需要联网：这一步恢复你原来的网络设置
            env.pop(k, None)
            if k in os.environ:
                env[k] = os.environ[k]
        rc, ver, err = sh(dsh + ["--version"], env=env)   # 走同一份清洗后环境（含 config.env，例如 ELECTRON_RUN_AS_NODE）
    if rc != 0:
        raise SystemExit(f"dsh --version 失败（退出码 {rc}），不创建评测配置")
    info["dsh_version"] = (ver or err).strip(); print(f"DSH {info['dsh_version']}")
    check_version(cfg, info["dsh_version"])
    for prof, plugins in profiles_of(cfg).items():
        print(f"== profile {prof}：从 headless 模板新建" + (f"，安装 {', '.join(plugins)}" if plugins else ""))
        if docker:
            p = isolation.docker_setup_profile(cfg, prof, plugins)
            if p.returncode != 0:
                print(f" ✘ {(p.stderr or p.stdout)[-800:]}"); return 1
        else:
            rc, o, e = sh(dsh + ["--profile", prof, "--from-default-profile", "headless", "--dump-config"], timeout=600, env=env)
            if rc != 0:
                print(f" {BAD} 新建失败：{(e or o)[-800:]}"); return 1
            for pl in plugins:
                rc, o, e = sh(dsh + ["plugin", "--profile", prof, "add", pl], timeout=1200, env=env)
                print(f" {OK if rc == 0 else BAD} 安装 {pl}" + ("" if rc == 0 else f"\n{(e or o)[-800:]}"))
                if rc != 0:
                    return 1
        pj = os.path.join(home, "profiles", prof, "package.json")
        info["profiles"][prof] = json.load(open(pj, encoding="utf-8")) if os.path.exists(pj) else None
    tdir = tasks_dir_of(cfg, a)
    cfg = dict(cfg, suite_dir=os.path.abspath(tdir))  # 审计 RT-03：通行证绑定实际生效的题集（含 --suite-dir）
    js_tasks = [t for t in run_bench.load_tasks(tdir, "all" if is_external_dir(tdir) else "pool")
                if t["grader"] == "polyglot_javascript"]
    has_js = bool(js_tasks)
    bad_js = [t["task_id"] for t in js_tasks
              if os.path.lexists(os.path.join(t.get("_task_dir") or os.path.join(tdir, t["task_id"]), "workspace", "node_modules"))]
    if bad_js:
        print(f" {BAD} 以下 JS 题的 workspace 已包含 node_modules，不能挂载只读测试工具包：{', '.join(bad_js[:5])}")
        return 1
    if not docker and has_js and not os.environ.get("DSHBENCH_SKIP_JS_CACHE"):
        print("== 预装 JS 测试工具（断网跑题时给模型自测用，判分也用它）")
        info["js_ready"] = preinstall_js(os.path.join(HERE, "..", "docker", "nodekit-package.json"))
    elif not has_js:
        print("== 题包里没有 JS 题，跳过 JS 测试工具预装")
    print("== 合成配置金丝雀")
    # dump 和本机探针使用实测宿主的模型声明格式。签发通行证时仍使用原配置，保留未固定版本的实验标识。
    launch_cfg = dict(cfg, dsh_version_pin=info["dsh_version"])
    allok = True; fid_skipped = writable
    for arm in active_arms(cfg):
        sdir = os.path.join(isolation.state_root(cfg), "setup-" + isolation.new_id())
        rc, o, e = dump_config(launch_cfg, arm, sdir); shutil.rmtree(sdir, ignore_errors=True)
        open(os.path.join(out, f"{arm}.dump.txt"), "w", encoding="utf-8").write(o + "\n--- stderr ---\n" + e)
        if "patch: entry" in e:   # 静默丢弃 = 该臂其实没被测到，必须当场失败
            miss = sorted(set(re.findall(r'patch: entry "([^"]+)" not found', e)))
            print(f" {BAD} {arm}: 覆盖层里有 dsh 不认识的插件 id：{', '.join(miss)}（这些条目被丢弃了）")
            print("     → 覆盖层与当前 dsh 版本不匹配，详见 docs/calibration-workflow.md；改好再跑，否则该臂的数据无效")
            allok = False
        if rc != 0:
            print(f" {BAD} {arm}: --dump-config 失败（覆盖层可能有当前 DSH 不认识的行）：{(e or o)[-600:]}"); allok = False; continue
        res = canary(cfg, arm, o, json.dumps(info["profiles"].get(isolation.profile_of(cfg, arm)) or {}))
        # 预设保真检查——该臂自称对齐的 agent preset，与实际合成配置逐行比对（漏行=这一臂名不副实）
        preset = cfg["arms"][arm].get("preset")
        if preset and not docker:
            fid_out = os.path.join(out, f"fidelity_{arm}.txt")
            rc2, o2, e2 = sh([sys.executable, os.path.join(HERE, "preset_fidelity.py"), "--arm", arm,
                              "--preset", preset, "--dump", os.path.join(out, f"{arm}.dump.txt"),
                              "--config", CONFIG, "--dsh-version", info.get("dsh_version") or "",
                              "--out", fid_out], timeout=300, env=env)  # 审计 R-09：透传 --config
            info.setdefault("fidelity", {})[arm] = {"preset": preset, "rc": rc2, "file": os.path.relpath(fid_out, ROOT)}
            mm = re.search(r"MISMATCH[^：]*：\s*(\d+)", o2 or "")
            nmis = int(mm.group(1)) if mm else 0
            res.append((rc2 == 0, f"保真检查（preset {preset}）：" + ("与合成配置一致" if rc2 == 0 else
                       (f"有 {nmis} 处 mismatch → {os.path.relpath(fid_out, ROOT)}" if rc2 == 1 else
                        f"无法判定（rc={rc2}）：{((o2 or '') + (e2 or '')).strip().splitlines()[-1:] or ''}"))))
        elif preset and docker:
            # 审计 R-05：docker 模式拿不到现网 profile 的预设 dump，做不了保真 → 不发通行证，开跑要显式 --unverified
            print(f" {WARN} {arm}: docker 模式下做不了保真检查（需要现网 profile 的预设 dump）；"
                  "这一实验不会发 setup 通行证，开跑需显式加 --unverified，结果会被标注")
            info.setdefault("fidelity", {})[arm] = {"preset": preset, "rc": None, "skipped": "docker"}
            fid_skipped = True
        sdir2 = os.path.join(isolation.state_root(cfg), "probe-" + isolation.new_id())
        try:
            pok, pmsg = boot_probe(launch_cfg, arm, sdir2)
        finally:
            shutil.rmtree(sdir2, ignore_errors=True)
        res.append((pok, "启动探针：" + pmsg)); info["arms"][arm] = res
        for ok, msg in res:
            print(f" {OK if ok else BAD} {arm}: {msg}"); allok &= ok
    print("== 泄漏自检（全部题目的任务文本与工作目录）")
    rc = subprocess.call([sys.executable, os.path.join(HERE, "leakcheck.py"), "--tasks", tdir])
    allok &= rc == 0
    if allok and not fid_skipped:
        try:
            vp = write_verified(cfg, out, info)
            info["verified"] = os.path.relpath(vp, ROOT)
            print(f" {OK} 已记录 setup 通行证：{os.path.relpath(vp, ROOT)}（之后改覆盖层/插件/DSH 版本需重跑 setup）")
        except (Exception, SystemExit) as ex:
            print(f" {BAD} 没能写 setup 通行证：{ex}"); allok = False
    json.dump(info, open(os.path.join(out, "setup.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    if info.get("js_ready") is False:
        print(f" {WARN} JS 依赖未就绪：含新增 JS 作答的批次会在访问上游前停止。")
    if run_bench.TEST_ONLY and allok:
        opt = " --unverified" if fid_skipped else ""
        print(f"下一步请预览计划。python bench/bench.py pre --plan{opt}")
    elif allok and fid_skipped:
        print("预设保真未验证，不发通行证；仅供诊断：python bench/bench.py smoke --plan --unverified")
    else:
        print("\n" + ("设置完成。先预览：python bench/bench.py smoke --plan" if allok else "设置失败：先排除上面的错误，不要启动正式评测。"))
    return 0 if allok else 1


# ---------------------------------------------------------------- 上游健康度（含通用 provider）
def upstream_key(cfg):
    docker = cfg.get("isolation", "env") == "docker"
    spec = isolation.provider_spec(cfg)
    key_env = spec["api_key_env"]
    try:
        cred = isolation.load_credentials(
            isolation.dsh_home(cfg, docker),
            include_deepseek=(key_env == "DEEPSEEK_API_KEY"),
            extra_keys=(key_env,),
        ) or {}
    except Exception:
        cred = {}
    if spec["kind"] == "wb":
        return cred.get(key_env) or os.environ.get(key_env)
    return os.environ.get(key_env) or cred.get(key_env)


def probe_upstream(cfg, timeout=90):
    """打一发 max_tokens=1 的探测请求：只关心“上游能不能出 token”。
    不用 DSH 自身探测。核对非流式响应结构和指定版本，避免错误页以 200 放行。"""
    import urllib.error, urllib.request
    spec = isolation.provider_spec(cfg)
    up = (cfg.get("upstream") or spec["default_upstream"]).rstrip("/")
    model = cfg.get("model") or spec["default_model"]
    url = up + spec["probe_path"]
    headers = {"content-type": "application/json"}
    headers.update(usage_proxy.attempt_headers(spec.get("extra_headers")))
    if spec["protocol"] == "openai":
        body = json.dumps({"model": model, "max_tokens": 1, "stream": False,
                           "messages": [{"role": "user", "content": "ping"}]}).encode()
        headers["authorization"] = "Bearer " + (upstream_key(cfg) or "")
    else:
        body = json.dumps({"model": model, "max_tokens": 1,
                           "messages": [{"role": "user", "content": "ping"}]}).encode()
        headers.setdefault("anthropic-version", "2023-06-01")
        headers["x-api-key"] = upstream_key(cfg) or ""
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机地址不能被系统代理劫走
    try:
        with opener.open(req, timeout=timeout) as r:
            status = getattr(r, "status", 200)
            try:
                data = json.loads(r.read(1024 * 1024 + 1))
            except (ValueError, UnicodeError):
                return False, status, "探测没有返回合法的模型 JSON"
            if not isinstance(data, dict) or data.get("error") or data.get("type") == "error":
                return False, status, "上游返回错误对象，而非模型响应"
            if spec["protocol"] == "openai":
                choices = data.get("choices")
                good = (isinstance(choices, list) and choices and isinstance(choices[0], dict)
                        and isinstance(choices[0].get("message"), dict))
            else:
                good = isinstance(data.get("content"), list)
            if not good:
                return False, status, "响应与所选 provider 协议不符"
            expected = cfg.get("model_version_expected")
            if expected and data.get("model") != expected:
                return False, status, "探测返回模型与 model_version_expected 不符或缺失"
            return True, status, ""
    except urllib.error.HTTPError as ex:
        try:
            msg = ex.read()[:300].decode("utf-8", "replace")
        except Exception:
            msg = ""
        return False, ex.code, msg
    except Exception as ex:
        return False, None, repr(ex)[:200]


def health_gate(cfg):
    """开跑前健康闸门：连续 provider_health_probes 次探测都通才放行。
    不通就**不启动**——2026-11-07 的教训是，上游账户池打空时开跑只会把数据烧成失败样本。"""
    need = max(1, int(cfg.get("provider_health_probes", 3))); streak = 0; last = None
    for _ in range(need * 6):
        ok, code, msg = probe_upstream(cfg)
        if ok:
            streak += 1
            if streak >= need:
                print(f" {OK} 上游健康闸门通过（连续 {need} 次 2xx）")
                return True
        else:
            streak = 0; last = f"{code} {msg[:160]}"
            print(f" {WARN} 上游探测失败：{last}")
            if code in (400, 401, 403, 404, 422) or (type(code) is int and 200 <= code < 300):
                print(f" {BAD} 配置、协议或模型不匹配，不重复探测，请先核实。")
                return False
        time.sleep(2 if ok else 10)
    print(f" {BAD} 上游健康闸门未通过（最后一次：{last}）。这一轮不启动：上游不可用时开跑只会烧数据。")
    return False


class Gate:
    """上游熔断 + 全局并发上限。

    2026-11-07 事故：wb-proxy 账户池被打空，9 槽满速连跑约 10 分钟，把 990 次里的 844 次烧成 exit1。
    这里做三件事：①运行中每 provider_probe_s 秒探测一次，连续失败就暂停所有槽（不烧数据）；
    ②暂停期间各槽在任务开始前排队；③最近 10 分钟供应商错误占比 > 20% 时把并发减半，回落再恢复。
    所有状态变化写 <runs>/_gate.jsonl，事后可对账。"""
    def __init__(self, cfg, out_dir):
        self.cfg = cfg
        self.maxp = max(1, int(cfg.get("max_parallel", 4)))
        self.sem = threading.Semaphore(self.maxp); self.held = 0
        self.paused = threading.Event(); self.paused_since = None; self.paused_total = 0.0
        self.probe_s = float(cfg.get("provider_probe_s", 30))
        self.fail_n = max(1, int(cfg.get("provider_fail_threshold", 3)))
        os.makedirs(out_dir, exist_ok=True)
        self.path = os.path.join(out_dir, "_gate.jsonl")
        self._stop = threading.Event(); self._fails = 0; self._streak = 0
        self._ev = []; self._lock = threading.Lock(); self._held = {}
        # Opt-in host admission guard.  A fixed concurrency number is not a memory budget:
        # during the 2026-12-22 run this host exhausted commit at mp4/mp8 and raised MemoryError.
        self.mem_guard = bool(cfg.get("host_memory_guard", False))
        self._mem_waiting = False
        self._th = threading.Thread(target=self._loop, daemon=True)
        if not cfg.get("_no_gate"):
            self._th.start()

    def _log(self, event, **kw):
        rec = {"ts": round(time.time(), 1), "iso": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": event, **kw}
        try:
            with self._lock, open(self.path, "a", encoding="utf-8") as f:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def _me(self):
        return self._held.setdefault(threading.get_ident(), {"held": False})

    def _memory_block(self):
        """Return a reason when new dispatch must wait; fail closed if readings fail."""
        if not self.mem_guard:
            return None
        try:
            reasons = host_resources.guard_reasons(self.cfg, host_resources.memory_status())
        except Exception as ex:  # unsupported host / transient read error: no evidence of headroom
            reasons = ["memory reading failed: %s: %s" % (type(ex).__name__, str(ex)[:160])]
        if not reasons:
            if self._mem_waiting:
                self._mem_waiting = False
                self._log("memory_resume")
            return None
        if not self._mem_waiting:
            self._mem_waiting = True
            self._log("memory_pause", reasons=reasons, commit_min_mb=self.cfg.get("host_commit_free_min_mb", 4096),
                      physical_min_mb=self.cfg.get("host_physical_free_min_mb", 1024))
            print(f" {WARN} 宿主可用内存低于准入线：暂停派发新作答（在途不杀）。{'；'.join(reasons)}")
        return "；".join(reasons)

    def wait(self):
        """槽侧：拿到并发许可并且不处于暂停/低内存态才返回。"""
        while not self._stop.is_set():
            if self.cfg.get("_halt_new") is not None and self.cfg["_halt_new"].is_set():
                return False
            if self.paused.is_set() or self._memory_block() is not None:
                time.sleep(2); continue
            if self.sem.acquire(timeout=2):
                # 排队期间可能刚好触发熔断、停止或宿主内存下降。先归还许可，再重新检查。
                if self.paused.is_set() or self._stop.is_set() or self._memory_block() is not None or (
                        self.cfg.get("_halt_new") is not None and self.cfg["_halt_new"].is_set()):
                    self.sem.release()
                    continue
                self._me()["held"] = True
                return True
        return False

    def done(self):
        st = self._me()
        if st.get("held"):
            st["held"] = False
            try:
                self.sem.release()
            except ValueError:
                pass

    def note(self, ok):
        """槽侧：一次运行结束（ok=False 表示供应商错误）。"""
        with self._lock:
            self._ev.append((time.monotonic(), not ok))

    def _loop(self):
        while not self._stop.wait(self.probe_s):
            ok, code, msg = probe_upstream(self.cfg)
            if ok:
                self._streak += 1; self._fails = 0
            else:
                self._fails += 1; self._streak = 0
                self._log("probe_fail", status=code, msg=(msg or "")[:200])
            if self._fails >= self.fail_n and not self.paused.is_set():
                self.paused.set(); self.paused_since = time.monotonic()
                self._log("pause", fails=self._fails, status=code)
                print(f" {WARN} 上游连续 {self._fails} 次不可用（{code}）：暂停所有槽，恢复后自动继续（{(msg or '')[:120]}）")
            elif self.paused.is_set() and self._streak >= 2:
                self.paused.clear()
                if self.paused_since is not None:
                    self.paused_total += time.monotonic() - self.paused_since; self.paused_since = None
                self._log("resume", streak=self._streak)
                print(f" {OK} 上游恢复：继续跑（累计暂停 {self.paused_total/60:.1f} 分钟）")
            self._adapt()

    def _adapt(self):
        if not self.cfg.get("adaptive_slots", True):
            return
        now = time.monotonic()
        with self._lock:
            self._ev = [(t, e) for t, e in self._ev if now - t < 900]
            recent = [(t, e) for t, e in self._ev if now - t < 600]
        # 降并发后低频任务可能永远攒不满每十分钟 20 份。
        # 最近十分钟内没有错误且已有实际成功作答才允许小样本恢复。
        if len(recent) < 20 and not (self.held and recent and not any(e for _, e in recent)):
            return
        ratio = sum(1 for _, e in recent if e) / len(recent)
        if ratio > 0.2 and self.held == 0:
            got = 0
            for _ in range(self.maxp - max(1, self.maxp // 2)):
                if self.sem.acquire(timeout=5):
                    got += 1
                else:
                    break
            self.held = got
            self._log("slowdown", ratio=round(ratio, 3), capacity=self.maxp - got)
            print(f" {WARN} 近 10 分钟供应商错误占 {ratio*100:.0f}%：并发 {self.maxp} → {self.maxp - got}")
        elif ratio < 0.05 and self.held:
            for _ in range(self.held):
                try:
                    self.sem.release()
                except ValueError:
                    pass
            self.held = 0
            self._log("restore", ratio=round(ratio, 3), capacity=self.maxp)
            print(f" {OK} 供应商错误回落到 {ratio*100:.0f}%：并发恢复 {self.maxp}")

    def close(self):
        self._stop.set()
        if self.paused_since is not None:
            self.paused_total += time.monotonic() - self.paused_since; self.paused_since = None
        self._log("close", paused_s=round(self.paused_total, 1))


def _rec_matches_suite(r, want_sha, want_src, is_ext):
    """核对历史记录与当前题目指纹/题源是否匹配，避免跨外部套件或改题后错误复用旧结果。"""
    tid = r.get("task_id")
    if tid not in want_sha:
        return False
    rsha = r.get("task_sha")
    if rsha:
        return rsha == want_sha[tid]
    if is_ext:
        return False
    if want_src.get(tid) and r.get("source") and r.get("source") != want_src.get(tid):
        return False
    return True


def _verify_graded_results(out_dir, want, last, use_docker=False):
    """自动评分（grading=after）后核实每份应评作答都有对应 rid 的有效评分记录且无 grader_error / work_missing。"""
    grades = {}
    for fp in sorted(glob.glob(os.path.join(out_dir, "results_*.jsonl"))):
        for r in integrity.iter_jsonl(fp):
            if not r.get("rid"):
                continue
            key = outcomes.attempt_key(r)
            if key not in grades or outcomes.stamp(r) >= outcomes.stamp(grades[key]):
                grades[key] = r
    missing_res = []
    err_res = []
    for k in want:
        att = last.get(k)
        if att is None or att.get("graded", True) is False:
            continue
        res = grades.get(outcomes.attempt_key(att))
        detail = (res.get("detail") or {}) if isinstance(res, dict) else {}
        # 结构兜底（grade_status=structural_only）按约定写 graded=False、pass=False：判分正常完成，只是没有数值真值、
        # 不进正确率（审计 G-09），不算 grader_error；接上外部真值判分器后 --regrade 重评。
        structural = res is not None and res.get("grade_status") == "structural_only" and res.get("graded") is False
        if res is None or res.get("pass") is None:
            missing_res.append(k)
        elif (
            not isinstance(res.get("pass"), bool) or "grader_error" in detail
            or (use_docker and not str(res.get("graded_on", "")).endswith("+docker"))
            or (res.get("graded") is False and not structural)
            or res.get("status") == "work_missing"
        ):
            err_res.append(k)
    return missing_res, err_res


def _rel(p):
    """相对包根目录显示；Windows 上跨盘符时 relpath 会抛 ValueError，退回绝对路径。"""
    try:
        return os.path.relpath(p, ROOT)
    except ValueError:
        return os.path.abspath(p)


# ---------------------------------------------------------------- 运行目录锁（审计 R-16）
RunLock = integrity.RunLock


def install_console_close_handler(on_close):
    """审计 R-13：Windows 关控制台窗口发 CTRL_CLOSE_EVENT（Ctrl+Break 是 CTRL_BREAK_EVENT），
    默认处理只给几秒就结束 Python，新进程组里的 DSH 子进程会残留。这里注册一个控制台处理函数，
    在被结束前同步做完“置 stop + 杀掉所有 DSH 进程树”。返回卸载函数；非 Windows 返回 None。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

        def _h(event):
            if event in (1, 2, 5, 6):  # CTRL_BREAK / CTRL_CLOSE / CTRL_LOGOFF / CTRL_SHUTDOWN
                try:
                    on_close()
                except Exception:
                    pass
            return False  # 交回默认处理（Ctrl+C 仍走 KeyboardInterrupt）
        cb = HANDLER(_h)
        k32 = ctypes.windll.kernel32
        if not k32.SetConsoleCtrlHandler(cb, True):
            return None
        return lambda: k32.SetConsoleCtrlHandler(cb, False)
    except Exception:
        return None


def interrupt_all(stop):
    """中断收尾：先置 stop（worker 看到就不再起新的 DSH），再杀掉登记在案的进程树并标成 interrupted。"""
    stop.set()
    for proc in list(run_bench.ACTIVE):
        run_bench.kill_tree(proc, interrupted=True)
    return _kill_eval_containers()


def _docker_accounting(port, log_name):
    """Read the proxy's in-memory accounting before docker rm, independent of the log mount."""
    import urllib.request
    from types import SimpleNamespace
    req = urllib.request.Request(f"http://127.0.0.1:{port}/__accounting",
                                 headers={"X-Tag-Token": run_bench.TAG_TOKENS[port]})
    with run_bench.LOCAL.open(req, timeout=15) as response:
        snapshot = json.load(response)
    if not isinstance(snapshot.get("unwritten_records"), list) or type(snapshot.get("log_errors")) is not int:
        raise ValueError("缺少容器记账明细")
    return SimpleNamespace(log=log_name, **snapshot)


def _recover_proxy_records(server, out_dir):
    """审计 RT-07：把记账代理因日志写失败而保留在内存里的已转发请求补写到单独文件（仍可记账）。
    返回 (已补写条数, 未落账总条数)。补写到 usage_recovered_<原日志名>，不会被误认为正常落账。"""
    recs = list(getattr(server, "unwritten_records", []) or [])
    if not recs:
        return 0, 0
    rec_path = os.path.join(os.path.abspath(out_dir),
                            "usage_recovered_" + os.path.basename(str(getattr(server, "log", "usage.jsonl"))))
    written = 0
    for rec in recs:
        try:
            integrity.append_jsonl(rec_path, rec, ensure_ascii=True, fsync=False); written += 1
        except OSError:
            break
    return written, len(recs)


def run_precheck(cfg, plan, docker, mode):
    """开跑前的硬检查。返回错误说明列表（空 = 可以跑）。"""
    errs = []
    # 审计 R-15：inline 判分会在固定的公共临时目录里解出明文答案；env 模式下同用户的其它 agent 正在跑就读得到。
    if not docker and mode == "inline" and int(cfg.get("max_parallel", 4) or 1) > 1:
        errs.append("env 隔离 + grading=inline 只允许 max_parallel=1：判分临时解出的明文答案对并行运行的 agent 可读。"
                    "改用 grading=after（默认），或把 max_parallel 设成 1")
    # 审计 R-17（下游#3）+ RT-09：README 口径是「work_root/state_root/dsh_home 等放在测试包目录下面，doctor 报 ✘，
    # 开跑前直接拒绝」。path_hazards 的 block（命中硬词）与 suspect（放在包目录下）都在开跑前拒绝，不再只提示。
    try:
        dsh = None if docker else run_bench.resolve_dsh(cfg)
    except SystemExit:
        dsh = None
    for level, name, path, why in isolation.path_hazards(cfg, leakcheck.RX, dsh, ROOT):
        if level in ("block", "suspect"):
            errs.append(f"{name}={path}：{why}。改成中性路径（例如 D:\\E1\\work、/home/<you>/e1/work）")
    return errs


# ---------------------------------------------------------------- 跑题（多槽并行）
def run_slots(cfg, plan, split, out_dir, only=None, tasks_dir=None):
    """plan: [(arm, [reps...])]。每个槽一个记账代理 + 一个线程；同一臂内题目串行。

    cfg.slot_shards > 1 时，每个 (臂, 重复组) 再按题目下标切成 k 份，各占一个槽（并发 = 槽数），
    用于单臂跑满并发；切片按题目原始顺序 i::k，槽之间题目不重叠。"""
    tdir = tasks_dir or TASKS
    os.makedirs(out_dir, exist_ok=True); docker = cfg.get("isolation", "env") == "docker"
    stop = threading.Event(); servers, threads, used = [], [], set(); counts = {}
    mode = run_bench.grading_mode(cfg)
    tasks = [t for t in run_bench.load_tasks(tdir, split, grader_cmd=cfg.get("external_grader_cmd"))
             if only is None or t["task_id"] in only]
    if not tasks or not plan or any(not entry[1] for entry in plan):
        print(f" {BAD} 没有可运行的题目、臂或遍次，拒绝空计划")
        return False
    if docker and (mode == "inline" or (mode == "after" and any(t["grader"] == "external_cmd" for t in tasks))):
        print(f" {BAD} Docker 作答需要容器判分。使用外部判分器时请选择 grading=manual，完成后显式运行 grade --host。")
        return False
    pre_errs = run_precheck(cfg, plan, docker, mode)
    if pre_errs:
        for e in pre_errs:
            print(f" {BAD} {e}")
        return False
    lock = RunLock(out_dir)
    if not lock.acquire():
        print(f" {BAD} {_rel(out_dir)} 正被另一个 bench 进程使用（{lock.holder()}）。"
              "同一个 runs 目录同时跑两次会重复作答、交错写记录；等那边跑完，或换一个目录。")
        raise SystemExit(2)
    try:
        return _run_slots_locked(cfg, plan, split, out_dir, only, tdir, docker, stop, servers, threads, used, counts, mode, tasks)
    finally:
        lock.release()
        isolation.release_nodekits()


def pending_grid(cfg, plan, tasks, tdir, out_dir):
    """与运行槽使用同一原始答卷口径。预算只针对尚需作答的格，不以评分条数代替。"""
    integrity.require_intact(out_dir)
    sha = {t["task_id"]: external_suite.task_fingerprint(t, t.get("_task_dir") or os.path.join(tdir, t["task_id"]))
           for t in tasks}
    sources = {t["task_id"]: t.get("source") for t in tasks}
    exp = cfg["_experiment"]["id"]
    ext = is_external_dir(tdir)
    host = isolation.host_platform(cfg)

    want = {(arm, tid, rep) for arm, reps in plan for rep in reps for tid in sha}
    if len(want) != len(tasks) * sum(len(reps) for _, reps in plan):
        raise SystemExit("运行计划有重复的臂、题或遍次")

    schedule = (cfg.get("_plan") or {}).get("schedule", {})
    limited = collections.defaultdict(set)
    reasons = collections.defaultdict(set)

    def matches(r):
        if provenance.experiment_id(r) != exp:
            return False
        # 检查同一实验所有阶段（而非只检查本次 --only 选中的格），避免改终点后付费续跑。
        if cfg.get("_plan") and r.get("status") != "dry":
            if provenance.digest(r.get("plan")) != provenance.digest(cfg["_plan"]):
                raise SystemExit("已有答卷与当前正式计划不一致或缺少计划记录。请恢复原配置和题单，或改用独立副本。")
            if r.get("host") != host:
                raise SystemExit("已有正式作答的平台未知或不同，请分目录运行。")
            tid = r.get("task_id")
            if tid in sha and r.get("task_sha") != sha[tid]:
                raise SystemExit(f"{tid} 的题目指纹缺失或已改变。请恢复原题库或改用独立副本，不自动重新付费作答。")
            # 上一阶段或 --only 之外的样本也影响最终结论，但不计入本次补跑预算。
            arm, rep = r.get("arm"), r.get("rep")
            if isinstance(arm, str) and type(rep) is int and outcomes.completed(r):
                planned = (arm, tid, rep) in want or any(
                    lo <= rep < hi for _, lo, hi in schedule.get(arm, ())
                    if type(lo) is int and type(hi) is int)
                if planned and (issues := outcomes.quality_issues([r])):
                    limited[arm].add((tid, rep))
                    reasons[arm].update(issues)
        return _rec_matches_suite(r, sha, sources, ext)

    # 续跑保护只针对本次排程内的格。排程外（例如只跑 rep0 时遗留的 rep9）旧冲突/未知状态
    # 单独留账诊断，不能阻止当前计划的格启动，也不应被当成本次输入。
    latest = latest_records(out_dir, prefer_attempt=True, predicate=matches, for_resume=True, only_keys=want)
    pending = set()
    for k in want:
        old = latest.get(k)
        if old and (outcomes.completed(old) or old.get("status") == "work_missing"):
            if old.get("host") and old["host"] != host:
                raise SystemExit(f"{k} 已存在另一平台 {old['host']} 的答卷，请分目录测试，不能跨平台续跑")
            continue
        pending.add((*k, sha[k[1]]))
    print(f"实验 {exp}：计划 {len(want)} 份，已有 {len(want) - len(pending)} 份，待作答 {len(pending)} 份。")
    for arm, cells in sorted(limited.items()):
        print(f" {WARN} {arm} 已有 {len(cells)} 格限制正式结论：{'、'.join(sorted(reasons[arm]))}。"
              "继续作答不会解除这些限制，不要自动重抽。")
    by_arm = collections.Counter(k[0] for k in pending)
    revised = {t["task_id"] for t in tasks if "revision_prompt" in t}
    extra = sum(k[1] in revised for k in pending)
    if extra:
        print(f"其中 {extra} 份需要两次交付。正常完成共启动 {len(pending) + extra} 次 DSH，未计供应商重试。")
    print("待作答分臂：" + "、".join(f"{name} {n}" for name, n in sorted(by_arm.items()))
          if pending else "无需调用上游，仅核对账本或补评。")
    cap = cfg.get("_max_new")
    if cap is not None and (cap < 0 or len(pending) > cap):
        print(f" {BAD} 待作答数超过 --max-new {cap} 或上限无效，未请求上游。")
        raise SystemExit(2)
    return pending


def _run_slots_locked(cfg, plan, split, out_dir, only, tdir, docker, stop, servers, threads, used, counts, mode, tasks):
    cfg = run_bench.prepare_experiment(cfg)
    cfg = dict(cfg, suite_dir=os.path.abspath(tdir))  # 审计 RT-03：check_verified/策略重算必须针对实际运行的题集
    experiment = cfg["_experiment"]
    if cfg.get("_require_verified"):
        check_version(cfg, experiment.get("dsh_version"))
    if not check_verified(cfg):
        return False
    with integrity.ledger_lock(out_dir, "_grade.lock"):
        pending = pending_grid(cfg, plan, tasks, tdir, out_dir)
        cfg = dict(cfg, _pending=pending)
        layout = _checked_slot_layout(cfg, plan, out_dir)
        if layout is None:
            return False
        if cfg.get("_require_verified") or cfg.get("_max_new") is not None or cfg.get("_plan_only"):
            pending_ids = {tid for _, tid, _, _ in pending}
            if not docker and any(t["grader"] == "polyglot_javascript" and t["task_id"] in pending_ids for t in tasks):
                kit = os.environ.get("DSHB_NODEKIT") or os.path.expanduser("~/.cache/nodekit")
                if not shutil.which("node") or not os.path.isfile(os.path.join(kit, "node_modules", "jest", "bin", "jest.js")):
                    print(f" {WARN} 新增 JS 题需要 Node 和 Jest，请重新 setup 或检查 DSHB_NODEKIT。未请求上游。")
                    if not cfg.get("_plan_only"):
                        return False
            if cfg.get("_plan_only"):
                print("仅核对计划：未探测上游、未作答、未评分。作答份数不是 API 请求数或金额上限。")
                return True
            if pending and not cfg.get("_no_gate") and not health_gate(cfg):
                return False
        if pending:
            if not _execute_slots(cfg, plan, split, out_dir, only, tdir, docker, stop, servers, threads, used, counts,
                                  tasks, layout=layout):
                return False
        if cfg.get("_require_verified"):
            integrity.require_intact(out_dir)
    # 自动评分在子进程里取得 _grade.lock；_run.lock 保持到最终对账。
    return _reconcile_slots(cfg, plan, out_dir, tdir, docker, mode, tasks)


def _checked_slot_layout(cfg, plan, out_dir):
    """在预览和健康探测之前冻结配置。--only 影响活跃分片数，不改变实验条件。"""
    shards = max(1, int(cfg.get("slot_shards", 1) or 1))
    slot_counts = collections.Counter(e[0] for e in plan)
    # 并发/分片也是实验条件。2026-12-22 的正式运行曾在同一 experiment id 内从
    # mp4→mp2→mp4→mp8→mp6→mp12；事后报告只能标“设计不一致，不下结论”。续跑时在
    # 发任何新请求之前与既有账本比较，变了就拒绝，而不是静默制造不可比数据。
    prior = (row for pattern in ("attempts_*.jsonl", "results_*.jsonl")
             for fp in glob.iglob(os.path.join(out_dir, pattern)) for row in integrity.iter_jsonl(fp))
    conflicts = provenance.execution_conflicts(prior, cfg["_experiment"]["id"], cfg, slot_counts, shards)
    if conflicts:
        print(f" {BAD} 拒绝续跑：同一实验 {cfg['_experiment']['id']} 的并发/分片条件已改变：{'；'.join(conflicts[:6])}")
        print("   恢复原配置后重试；若确实要改并发，请先完整备份并将旧 runs 目录改名归档，再用空的新 runs 目录重新 setup、登记为新实验。未请求上游。")
        return None
    return shards, slot_counts


def _execute_slots(cfg, plan, split, out_dir, only, tdir, docker, stop, servers, threads, used, counts, tasks, *, layout=None):
    if layout is None:
        layout = _checked_slot_layout(cfg, plan, out_dir)
        if layout is None:
            return False
    if not cfg.get("_pending"):
        return True  # 私有入口缺 _pending 时同样 fail-closed，不启动 Gate 或代理。
    # 基础设施故障只阻止新作答，不把其它槽已成功的在途答卷误记为用户中断。
    halt = threading.Event()
    shards, slot_counts = layout
    active_shards = min(shards, len(tasks))
    cfg = dict(cfg, _halt_new=halt, slot_shards=shards, _active_shards=active_shards)
    if shards > 1:
        ids_all = [t["task_id"] for t in tasks]
        groups = [set(ids_all[j::shards]) for j in range(active_shards)]
        expanded = []
        for arm, reps in plan:
            for g in groups:
                if g:
                    expanded.append((arm, reps, g))
        plan = expanded

    def worker(key, arm, reps, port, slot_only=None):  # 槽内异常也要能对账，不能安静地少跑
        try:
            slot_cfg = dict(cfg, _slots_per_arm=slot_counts[arm])
            counts[key] = run_bench.run_slot(slot_cfg, arm, reps, split, tdir, out_dir, port,
                                             only=only if slot_only is None else slot_only, stop=stop)
        except KeyboardInterrupt:
            raise
        except BaseException as ex:  # 连 SystemExit 也要接住——配置不全时 run_slot 会 raise SystemExit，
            halt.set()
            counts[key] = 0           # 原来它会把整个槽悄悄带走（无记录、无提示），正是最难查的那类“少跑”
            print(f" {BAD} 槽 {arm} r{reps} 异常退出：{type(ex).__name__}: {str(ex)[:200]}")
    spec = isolation.provider_spec(cfg)
    base = cfg.get("proxy_base_port", 8700); upstream = cfg.get("upstream") or spec["default_upstream"]
    inject_u = bool(spec.get("inject_usage", False)); extra_hdrs = spec.get("extra_headers") or None
    def _sig(_n, _f):
        raise KeyboardInterrupt  # SIGTERM/SIGHUP 复用同一条收尾路径（审计 P1-2）
    _prev = {}
    gate = None
    dropped = 0
    rejected = 0
    log_errors_total = 0
    completed = False
    uninstall_close = None
    marker_dir = os.path.abspath(out_dir)
    markers_before = {}
    accounted_markers = set()
    for _mp in glob.glob(os.path.join(marker_dir, "usage_*.errors.jsonl")):
        try:
            markers_before[_mp] = os.path.getsize(_mp)
        except OSError:
            markers_before[_mp] = 0
    try:
        # SIGBREAK：Windows 的 Ctrl+Break（审计 R-13）；关窗口另由 install_console_close_handler 兜住
        for sig in {signal.SIGTERM, getattr(signal, "SIGHUP", signal.SIGTERM), getattr(signal, "SIGBREAK", signal.SIGTERM)}:
            try:
                previous = signal.getsignal(sig)
                signal.signal(sig, _sig)
                _prev[sig] = previous
            except (ValueError, OSError):
                pass
        uninstall_close = install_console_close_handler(lambda: interrupt_all(stop))
        gate = Gate(cfg, out_dir)
        run_bench.GATE = gate
        first_slot = {}
        for i, entry in enumerate(plan):
            if halt.is_set():
                break
            arm, reps = entry[0], entry[1]
            slot_only = entry[2] if len(entry) > 2 else None
            first_slot.setdefault(arm, i)  # 每个臂的第一个槽用它配置的端口，同臂后续槽用 base+50+i
            port = cfg["arms"][arm]["proxy_port"] if first_slot[arm] == i else base + 50 + i
            if port > 65535:
                port = 8700
            while port in used or not port_free(port):
                port = 1024 if port == 65535 else port + 1
            used.add(port)
            log_name = f"usage_{arm}_r{reps[0]}.jsonl" if slot_only is None else f"usage_{arm}_r{reps[0]}_s{i}.jsonl"
            token = isolation.new_id() + isolation.new_id()  # /__tag 令牌，只在本进程里（审计 R-08）
            try:
                if docker:
                    container = isolation.docker_start_proxy(
                        port, os.path.abspath(out_dir), log_name, upstream, inject_usage=inject_u,
                        extra_headers=extra_hdrs, image=cfg.get("_docker_image"), tag_token=token)
                    servers.append(("docker", (container, port, log_name)))
                else:
                    srv = usage_proxy.start(port, os.path.join(out_dir, log_name), upstream,
                                            inject_usage=inject_u, extra_headers=extra_hdrs, tag_token=token, scoped=True,
                                            error_marker=os.path.join(os.path.abspath(out_dir), log_name + ".errors.jsonl"))
                    servers.append(("local", srv)); run_bench.PROXIES[port] = srv
            except (OSError, ValueError, RuntimeError) as ex:
                halt.set()
                progress = (f"已有 {len(threads)} 个槽启动，可能已请求上游，请先核对账本再续跑"
                            if threads else "本次未启动作答槽")
                print(f" {BAD} 记账代理启动失败（端口 {port}）：{ex}；{progress}")
                return False
            run_bench.TAG_TOKENS[port] = token
            th = threading.Thread(target=worker, daemon=True, args=((arm, tuple(reps), i), arm, reps, port, slot_only))
            th.start(); threads.append(th); time.sleep(2)  # 错开启动
        print(f"已启动 {len(threads)} 个并行槽：" + "；".join(f"{e[0]} 重复{e[1]}" + (f" 片{e[2] and len(e[2])}" if len(e) > 2 else "") for e in plan)
              + f"。Ctrl+C 可中断，重跑同一命令即续跑（slot_shards={shards}）。")
        while any(t.is_alive() for t in threads):
            time.sleep(1)
        completed = True
    except KeyboardInterrupt:
        print("\n收到中断：正在结束当前题目的 DSH 进程，并清理评测容器……")
    finally:
        try:
            if not completed:
                interrupt_all(stop)
            if gate is not None:
                try:
                    gate.close()
                except Exception as ex:
                    print(f" {WARN} 熔断器收尾失败：{ex}")
            if not completed:
                for thread in threads:
                    thread.join(timeout=30)
                interrupt_all(stop)  # 审计 R-13：第二轮——join 期间刚好起来的进程也要杀掉
        finally:
            if uninstall_close:
                try:
                    uninstall_close()
                except Exception:
                    pass
            run_bench.GATE = None
            for kind, server in servers:
                try:
                    if kind == "docker":
                        name, port, log_name = server
                        try:
                            server = _docker_accounting(port, log_name)
                        finally:
                            isolation.docker_stop_proxy(name)
                    else:
                        try:
                            usage_proxy.drain(server)
                            server.shutdown()
                        finally:
                            server.server_close()
                except Exception as ex:
                    halt.set()
                    print(f" {BAD} 记账代理收尾失败，无法核实用量：{ex}")
                if getattr(server, "active", 0):
                    halt.set()
                    print(f" {BAD} 代理仍有未完成的请求，无法核实用量")
                dropped += getattr(server, "dropped", 0) or 0
                rejected += getattr(server, "tag_rejected", 0) or 0
                n_err = getattr(server, "log_errors", 0) or 0
                log_errors_total += n_err
                if n_err:
                    if kind == "docker":
                        accounted_markers.add(os.path.join(marker_dir, server.log + ".errors.jsonl"))
                    print(f" {BAD} 记账代理有 {n_err} 次请求已转发但用量日志写入失败（{getattr(server, 'last_log_error', '?')}）；"
                          "这不是连接断开，dropped 计数未包含它")
                    recs = list(getattr(server, "unwritten_records", []) or [])
                    if recs:
                        written, total = _recover_proxy_records(server, out_dir)
                        rec_path = os.path.join(os.path.abspath(out_dir),
                                                "usage_recovered_" + os.path.basename(str(getattr(server, "log", "usage.jsonl"))))
                        if written:
                            print(f" {WARN} 已把 {written} 条未落账请求补写到 {_rel(rec_path)}（仍需人工核对后再使用本批用量）")
                        if written < total:
                            print(f" {BAD} 另有 {total - written} 条已转发请求无法记账（磁盘/权限故障），费用不可核实")
            for p_ in used:
                run_bench.TAG_TOKENS.pop(p_, None)
                run_bench.PROXIES.pop(p_, None)
            # 本地代理已由 server.log_errors 计数。只有容器需借助标记文件汇总本轮新增行。
            container_markers = glob.glob(os.path.join(marker_dir, "usage_*.errors.jsonl")) if docker else []
            for _mp in sorted(set(container_markers) - accounted_markers):
                try:
                    added = os.path.getsize(_mp) - markers_before.get(_mp, 0)
                except OSError:
                    continue
                if added > 0:
                    try:
                        with open(_mp, "rb") as marker:
                            marker.seek(markers_before.get(_mp, 0))
                            n_lines = sum(1 for ln in marker if ln.strip())
                    except OSError:
                        n_lines = 0
                    log_errors_total += max(1, n_lines)
                    print(f" {BAD} 代理容器记录了用量日志写入失败：{os.path.basename(_mp)}（{added} 字节）")
            for sig, previous in _prev.items():
                signal.signal(sig, previous)
    if not completed or halt.is_set():
        return False
    if gate.paused_total > 1:
        print(f"   （本轮上游熔断累计暂停 {gate.paused_total/60:.1f} 分钟，明细见 {os.path.relpath(gate.path, ROOT)}）")
    if dropped:  # 客户端中途断开很常见（重试/取消），别当错误刷屏
        print(f"   （记账代理有 {dropped} 次连接没有正常收尾：DSH 主动断开或上游中途断开；"
              "上游断开的那次请求在用量日志里记为 incomplete，按已收到的部分记账）")
    if rejected:
        print(f" {WARN} 记账代理拒绝了 {rejected} 次没带令牌的改标签请求（/__tag）：被测进程试图改记账标签，记账未受影响")
    if log_errors_total:
        print(f" {BAD} 记账代理有 {log_errors_total} 次用量日志写入失败：已成功转发的付费请求未正常落账/需人工核对 recovered 文件；"
              "本批用量与费用不可核实，停止后续阶段（这不是连接 dropped，也不代表请求没发生）")
        return False
    return True


def _reconcile_slots(cfg, plan, out_dir, tdir, docker, mode, tasks):
    experiment = cfg["_experiment"]
    # 执行前的逻辑计划不分片，覆盖每个臂×题×遍恰好一次。
    is_ext = is_external_dir(tdir)
    want_sha = {t["task_id"]: external_suite.task_fingerprint(t, t.get("_task_dir") or os.path.join(tdir, t["task_id"])) for t in tasks}
    want_src = {t["task_id"]: t.get("source") for t in tasks}
    # 按结果文件对账，而不是按“这一次调用跑了几道”。
    # 旧做法用本次计数，续跑时（大部分题已完成被跳过）必然误报“少跑”；历史上的 crash 行修好重跑后也会永久报错；
    # 而 leak_blocked/dry 也被算成“完成”。这里以每个 (臂, 题, 重复) 的**最后一条**记录为准，只有真正判过分才算完成。
    want = [(arm, t["task_id"], rep) for arm, reps in plan for rep in reps for t in tasks]
    last = latest_records(out_dir, prefer_attempt=mode != "inline", predicate=lambda r: (
        provenance.experiment_id(r) == experiment["id"] and _rec_matches_suite(r, want_sha, want_src, is_ext)),
        only_keys=set(want))
    missing = [k for k in want if k not in last]
    bad = {}
    for k in want:
        r = last.get(k)
        if r is not None and not outcomes.completed(r, inline=mode == "inline"):
            bad[r.get("status")] = bad.get(r.get("status"), 0) + 1
    if not missing and not bad:
        # 测试与评分隔离。整段作答全部结束、且对账通过后才进入评分（after）；manual 只作答。
        if mode == "after":
            print("\n== 作答阶段结束，开始统一评分（答案此时才逐题临时解出）")
            grc = grade_runs_dir(out_dir, use_docker=docker, tasks_dir=tdir, grader_cmd=cfg.get("external_grader_cmd"),
                                 experiment=experiment["id"], image=cfg.get("_docker_image"))
            if grc != 0:
                print(f" {BAD} 自动评分失败（grade_runs.py 退出码 {grc}）：请检查评分报错后重跑 grade。")
                return False
            miss_r, err_r = _verify_graded_results(out_dir, want, last, use_docker=docker)
            if miss_r or err_r:
                if miss_r:
                    print(f" {BAD} 自动评分后仍有 {len(miss_r)} 份答卷缺少有效评分记录（例如 {miss_r[0]}）。")
                if err_r:
                    print(f" {BAD} 自动评分后仍有 {len(err_r)} 份答卷存在 grader_error（例如 {err_r[0]}）。")
                return False
        elif mode == "manual" and not run_bench.TEST_ONLY:
            print(f"\n作答完成，尚未评分。评分：python bench/bench.py grade --runs {os.path.basename(out_dir)}（可以在另一台工具齐全的机器上做）")
        return True
    if bad and mode == "inline" and any(k in ("ok", "work_missing") or outcomes.FAILURE.fullmatch(str(k)) for k in bad):
        print(f" {BAD} 已有答卷未通过评分核对。请先恢复归档、检查评分或排除原因，运行 grade 补评，不会自动重抽。")
        return False
    if bad:
        print(f" {BAD} 有运行没跑成：" + "，".join(f"{s} {n} 次" for s, n in bad.items()) +
              "（provider_error 看 _gate.jsonl 与 stderr；crash 看 traceback；leak_blocked 看 _logs/<ID>/preflight_leaks.json）")
        if "provider_error" in bad:
            print("   供应商不可用的运行**不算答案**：重跑同一条命令会自动补这些（它们不占位）。")
    if missing:
        print(f" {BAD} 计划 {len(want)} 次运行，还有 {len(missing)} 次没有结果（例如 {missing[0]}）。")
    print("   修好原因后重跑同一命令即可只补这些。")
    return False


def grade_runs_dir(out_dir, regrade=False, prefix=None, use_docker=False, tasks_dir=None, grader_cmd=None,
                   legacy_unhashed="auto", use_host=False, experiment=None, image=None):
    tdir = tasks_dir or TASKS
    cmd = [sys.executable, os.path.join(HERE, "grade_runs.py"), "--runs", out_dir, "--tasks", tdir, "--config", CONFIG,
           "--legacy-unhashed", legacy_unhashed]
    if grader_cmd:
        cmd += ["--grader-cmd", grader_cmd if isinstance(grader_cmd, str) else json.dumps(grader_cmd, ensure_ascii=False)]
    cmd += (["--regrade"] if regrade else []) + (["--docker"] if use_docker else [])
    cmd += (["--host"] if use_host else []) + (["--experiment", experiment] if experiment else [])
    cmd += (["--image", image] if image else []) + (["--prefix"] + list(prefix) if prefix else [])
    return subprocess.call(cmd)


def cmd_grade(a):
    """评分阶段单独命令。默认把 runs_smoke / runs_pre / runs 里所有待评答卷都评掉。"""
    cfg = cfg_load() if os.path.exists(CONFIG) else {}
    tdir = tasks_dir_of(cfg, a)
    gcmd = getattr(a, "grader_cmd", None) or cfg.get("external_grader_cmd")
    legacy = getattr(a, "legacy_unhashed", "auto") or "auto"
    dirs = [a.runs] if a.runs else ["runs_smoke", "runs_pre", "runs"]
    rc = 0
    for d in dirs:
        p = os.path.join(ROOT, d)
        if os.path.isdir(p):
            rc |= grade_runs_dir(p, a.regrade, a.prefix, use_docker=getattr(a, "docker", False),
                                 tasks_dir=tdir, grader_cmd=gcmd, legacy_unhashed=legacy,
                                 use_host=getattr(a, "host", False), experiment=getattr(a, "experiment", None))
    return rc


def split_reps(reps, k):
    k = max(1, min(k, len(reps)))
    return [reps[i::k] for i in range(k)]


def tool_surface(out_dir, run_ids):
    """从会话记录里数每个臂**实际调到的工具名**。
    金丝雀只能证明配置树长得对；跑起来看到什么工具，才能证明这一臂真的是“原生 / ops_* / run_code”。
    （插件升级后最容易出的问题就是：配置检查全绿，实际工具面已经换了或没了。）
    审计 RT-01：只统计宿主进程直接捕获的 events.jsonl；agent 可写目录里的 session/ 事件不作为 smoke 工具面依据。"""
    surf = {}
    mp = os.path.join(out_dir, "_map.jsonl")
    if not os.path.exists(mp):
        return surf
    for m in integrity.iter_jsonl(mp):
        rid = m.get("rid")
        if rid not in run_ids:
            continue
        arm = m.get("arm"); d = os.path.join(out_dir, "_logs", rid)
        c = surf.setdefault(arm, {})
        # 只采信宿主捕获的 events.jsonl 里的结构化调用事件；session/（agent 可写）不作为门禁证据。
        summary = run_bench.events_summary(os.path.join(d, "events.jsonl"), None)
        for name, stats in summary["tool_stats"].items():
            if stats["calls"]:
                c[name] = c.get(name, 0) + stats["calls"]
    return surf


def gated(cfg, a):
    """命令行入口开跑：要求 setup 通行证（审计 R-05）；--unverified 显式放行并在每条记录上标注。"""
    validate_launch(cfg)
    cfg = dict(cfg)
    if cfg.get("grade_time_scale") is not None and run_bench.grading_mode(cfg) == "inline":
        os.environ["DSHB_GRADE_TIME_SCALE"] = str(cfg["grade_time_scale"])
    cfg["_require_verified"] = True
    cfg["_plan_only"] = bool(getattr(a, "plan", False))
    cfg["_max_new"] = getattr(a, "max_new", None)
    cfg["_no_gate"] = bool(getattr(a, "no_gate", False))
    cfg["_unverified"] = bool(getattr(a, "unverified", False))
    if cfg.get("isolation") == "docker" and isolation.home_mount_mode(cfg) == "rw" and not cfg["_unverified"]:
        raise SystemExit("docker_home_mount=rw 仅限诊断，请显式添加 --unverified 或使用默认 profile-ro")
    return cfg


def cmd_smoke(a):
    cfg = cfg_load(); out = os.path.join(ROOT, "runs_smoke")
    tdir = tasks_dir_of(cfg, a)
    ids = cfg.get("smoke_tasks") or []
    catalog = [t["task_id"] for t in run_bench.load_tasks(tdir, "all", grader_cmd=cfg.get("external_grader_cmd"))]
    if is_external_dir(tdir) and (not ids or ids == ["know-mmlupro-8263", "long-needle-single-S-0"]):
        ids = catalog[:2]
        print(f"外部题库冒烟使用前两题（不足两题时取现有题）：{ids}")
    if not ids:  # 空列表会让 run_slot 的 if only: 失效 → 一次跑满全部题目，这里直接拦下
        print(f" {BAD} config.json 的 smoke_tasks 为空：冒烟必须指定 1~3 道题（否则会跑满全部题目）。")
        return 1
    known = set(catalog)
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 3 or any(not isinstance(i, str) or i not in known for i in ids)
            or len(set(ids)) != len(ids)):
        print(f" {BAD} smoke_tasks 必须是当前题库内 1–3 个不重复的有效题号")
        return 2
    enabled = active_arms(cfg, a.arms)
    if not enabled or (a.arms is not None and (len(enabled) != len(a.arms) or set(enabled) != set(a.arms))):
        print(f" {BAD} 请指定已启用、非重复的冒烟臂")
        return 2
    plan = [(arm, [0]) for arm in enabled]
    cfg = gated(cfg, a)
    cfg = run_bench.prepare_experiment(cfg)
    experiment_id = cfg["_experiment"]["id"]
    ok = run_slots(cfg, plan, "all", out, only=ids, tasks_dir=tdir)
    if not ok or cfg.get("_plan_only"):
        return 0 if ok else 1
    manual = run_bench.grading_mode(cfg) == "manual"
    import analyze
    price = analyze.load_price(CONFIG)  # 跟随 currency/价表，不再写死 usd 键
    scope = analyze.report_scope(CONFIG, tasks_dir=tdir, only=ids)
    res = analyze.load(out, price, scope=scope, experiment=experiment_id)
    bad = 0
    active = active_arms(cfg, a.arms)
    smoke_rows = {arm: {tid: row for (tid, rep), row in res.get(arm, {}).items() if rep == 0} for arm in active}
    # 待评和结构成绩不参与正确率，但需要与正式成绩相同的模型、记账和工具证据。
    for row in analyze.EXCLUDED:
        if (row.get("arm") in smoke_rows and row.get("task_id") in ids and row.get("rep") == 0
                and row.get("status") == "ok" and not row.get("leak_suspect")
                and (outcomes.structural(row) or (manual and row.get("grade_status") == "pending"))):
            smoke_rows[row["arm"]][row["task_id"]] = row
    observed_models = {arm: analyze.served_models(rows) for arm, rows in smoke_rows.items()}
    print("\n== 冒烟结果")
    for arm, results in smoke_rows.items():
        for tid in ids:
            r = results.get(tid)
            if r is None:
                bad += 1
                print(f" {BAD} {arm:6s} {tid:32s} 缺少当前实验的有效作答记录")
                continue
            u = r.get("usage", {})
            tok = analyze.token_total(u)
            good = (r["status"] == "ok" and tok > 0 and not r["usage_missing"]
                    and not analyze.model_unconfirmed(r, cfg))
            if outcomes.structural(r):
                good = good and r.get("structural_pass") is True
                label = "结构通过" if r.get("structural_pass") else "结构未通过"
            elif r.get("grade_status") == "pending":
                label = "待评分"
            else:
                label = "判分对" if r.get("pass") else "判分错"
            bad += not good
            print(f" {OK if good else BAD} {arm:6s} {tid:32s} {label}  状态 {r['status']}  "
                  f"代理记到 {u.get('requests', 0):.0f} 次请求 / {tok/1e3:.1f}k token  事件自报 {r.get('events', {}).get('ev_total', 0)/1e3:.1f}k")
    want_model = cfg.get("model_version_expected")
    for arm, observed in observed_models.items():
        print(f" {arm} 服务端模型：{sorted(m or '（未返回）' for m in observed)}；期望 {want_model}")
        if want_model and observed != {want_model}:
            bad += 1
    if len(set().union(*observed_models.values())) > 1:
        print(f" {BAD} 各臂返回的服务端模型不一致，请先核实路由。")
        bad += 1
    surf = tool_surface(out, {r["rid"] for rs in smoke_rows.values() for r in rs.values() if r.get("rid")})
    # 审计 RT-01：工具面门禁只认宿主捕获的 events.jsonl；缺宿主事件（或只有 agent 可写 session）时明确失败。
    missing_host_ev = []
    for arm, results in smoke_rows.items():
        for tid in ids:
            r = results.get(tid)
            if r is None:
                continue
            evs = r.get("events") or {}
            if evs.get("source") not in ("events", "session+events"):
                missing_host_ev.append(f"{arm}/{tid}={evs.get('source')!r}")
    if missing_host_ev:
        print(f" {BAD} 缺少宿主捕获的可信 events.jsonl，工具面不能采信 agent 可写会话：" + "、".join(missing_host_ev[:6]))
        bad += 1
    print("\n== 工具面实测（宿主捕获的 events.jsonl 里真正调到的工具；这是各臂“处理”是否真的生效的直接证据）")
    for arm in active_arms(cfg, a.arms):
        names = surf.get(arm, {})
        exm = cfg["arms"][arm].get("expect", {})

        def hit(pat):
            return sorted(n for n in names if (n.startswith(pat[:-1]) if pat.endswith("*") else n == pat))

        print(f" {arm:9s} " + (", ".join(f"{n}×{c}" for n, c in sorted(names.items(), key=lambda kv: -kv[1])[:8])
                               or "（会话里没看到工具调用）"))
        anyw = exm.get("toolsAny") or []
        if anyw:
            got = sorted({n for pat in anyw for n in hit(pat)})
            print(f" {'✔' if got else '✘'} {arm}: 应至少出现其中一种工具（{'/'.join(anyw)}），实际 " + (", ".join(got) or "无"))
            bad += not got
        for pat in exm.get("toolsNone") or []:
            got = hit(pat)
            print(f" {'✔' if not got else '✘'} {arm}: 不应出现工具「{pat}」（实际 " + (", ".join(got) or "无") + "）")
            bad += bool(got)
    if analyze.EXCLUDED:
        omitted = [r for r in analyze.EXCLUDED if r.get("arm") in smoke_rows and r.get("rep") == 0]
        leak = sum(r.get("status") in ("leak_blocked", "dry") for r in omitted)
        crash = sum(r.get("graded") is False and r.get("status") not in ("leak_blocked", "dry", "ok") for r in omitted)
        if leak:
            print(f" {BAD} 启动前泄漏自检拦下 {leak} 次运行（原因见 runs_smoke/_logs/<ID>/preflight_leaks.json）")
        if crash:
            print(f" {BAD} {crash} 次运行没跑成也没判分（看 runs_smoke/_logs/<ID>/stderr.txt，常见是配置/凭据问题）")
    if not any(smoke_rows.values()):
        bad += 1; print(f" {BAD} 一次都没跑成")
    blank = [arm for arm, rows in smoke_rows.items() if rows and all(
        outcomes.usable(r) and not r["pass"] for r in rows.values())]
    if blank and not bad:
        print(f" {WARN} {', '.join(blank)} 冒烟题全部判错。仅确认链路可用；先核查交付物和判分明细，不要直接扩跑。")
    print("\n" + ("冒烟链路通过。正式作答前请先用 stage1 --plan（带目标套件参数）核对预算。" if not bad else
                  "有 ✘：常见原因是 API Key 没配、覆盖层没生效（代理记到 0 次请求）、DSH 报错。每次运行的日志在 runs_smoke/_logs/<随机ID>/ 下，ID 对应哪道题见 runs_smoke/_map.jsonl。"))
    return 1 if bad else 0


def cmd_forget(a):
    if not all(a.prefix):
        raise SystemExit("题号前缀不能为空")
    with integrity.maintenance_lock(os.path.join(ROOT, a.runs)):
        return _forget_locked(a)


def _archive_records(out_dir, jobs):
    """先把选中的完整记录追加到历史，然后才替换活动账本。"""
    history = os.path.join(out_dir, "_forgotten.jsonl")
    if any(not isinstance(row, dict) for _, row in integrity.iter_jsonl_raw(history)):
        raise SystemExit("历史作废记录含损坏行，请先核实 _forgotten.jsonl。未改动活动账本。")
    integrity.append_raw_jsonl(history, b"\n".join(line for _, _, drop in jobs for line in drop))
    for fp, keep, _ in jobs:
        integrity.rewrite_jsonl(fp, keep)
    return history


def _forget_locked(a):
    """按前缀作废。指定批次或外部题库时先按当前题库指纹限定来源。"""
    out_dir = os.path.join(ROOT, a.runs)
    batch = getattr(a, "batch", None)
    cfg = cfg_load() if os.path.isfile(CONFIG) else {}
    tdir = tasks_dir_of(cfg, a)
    scope = None
    if batch or is_external_dir(tdir):
        tasks = run_bench.load_tasks(tdir, "all", grader_cmd=cfg.get("external_grader_cmd"))
        scope = {t["task_id"]: external_suite.task_fingerprint(t) for t in tasks
                 if (not batch or (t.get("batch") or "base") == batch)}
        if not scope:
            print(f" {BAD} 当前题库没有匹配的题（batch={batch}），未改动账本。")
            return 1

    jobs = []
    for kind in ("results", "attempts"):
        for fp in sorted(glob.glob(os.path.join(out_dir, kind + "_*.jsonl"))):
            keep, drop = [], []
            for raw, r in integrity.iter_jsonl_raw(fp):
                tid = str(r.get("task_id") or "") if isinstance(r, dict) else ""
                hit = tid.startswith(tuple(a.prefix))
                if hit and scope is not None:
                    hit = tid in scope
                    if hit and not r.get("task_sha"):
                        print(f" {BAD} {tid} 缺少指纹，无法确认所属题库。未改动账本。")
                        return 2
                    hit = hit and r["task_sha"] == scope[tid]
                (drop if hit else keep).append(raw)
            if drop:
                jobs.append((fp, keep, drop))
    n = sum(len(drop) for _, _, drop in jobs)
    if jobs:
        _archive_records(out_dir, jobs)
    print(f"已移出 {n} 条记录（作答与评分记录合计）" + (f"（备份在 {a.runs}/_forgotten.jsonl）" if n else "") + "。")
    return 0


def batch_selection(cfg, tdir, split, batch, only):
    """先选本轮角色，再按当前题库的批次取交集；插件压测批次可显式选 suite 题。"""
    if not batch:
        return split, only
    rows = [t for t in run_bench.load_tasks(tdir, "all", grader_cmd=cfg.get("external_grader_cmd"))
            if (t.get("batch") or "base") == batch]
    roles = {"main", "reserve"} if split == "pool" else {split}
    if split != "all":
        selected = [t for t in rows if t.get("role", "main") in roles]
        if not selected:
            split = "all"
            selected = [t for t in rows if t.get("role") == "suite"]
        rows = selected
    ids = {t["task_id"] for t in rows}
    return split, ids if only is None else only & ids


def _eligible_plan(tasks, only):
    """按完整题单检查，不能用 --only 绕过，也不能自动缩小历史计划。"""
    blocked = sorted(t["task_id"] for t in tasks
                     if (only is None or t["task_id"] in only) and suites.diagnostic_only(t))
    if blocked:
        print(f" {BAD} 题单中有仅供诊断的题，不能预跑校准或正式作答：{', '.join(blocked)}。"
              "请在独立副本用 v2-core 或 full-trusted 开始新主测，旧题单可用 report 复核。")
        return False
    return True


def cmd_pre(a):
    cfg = cfg_load()
    count = cfg.get("pre_repeats", 2)
    if type(count) is not int or count < 1 or (cfg.get("base_arm") or "std") not in active_arms(cfg):
        print(f" {BAD} 请启用有效的预跑基准臂，并设置正整数 pre_repeats")
        return 2
    if run_bench.TEST_ONLY and count > 100:
        raise SystemExit("精简包一次最多支持 100 遍")
    if a.slots < 0:
        print(f" {BAD} --slots 不能为负数")
        return 2
    reps = list(range(count))
    tdir = tasks_dir_of(cfg, a)
    only = None
    split = "all" if is_external_dir(tdir) else "pool"
    if getattr(a, "suite", None):
        s_ids = suites.load_suite(a.suite)["task_set"]
        only = s_ids if only is None else (only & s_ids)
        split = "all"
    split, only = batch_selection(cfg, tdir, split, getattr(a, "batch", None), only)
    _pool_tasks = run_bench.load_tasks(tdir, split, grader_cmd=cfg.get("external_grader_cmd"))
    if not _pool_tasks:
        print(f" {BAD} 题单为空：{tdir}（{split}）")
        return 2
    if only is not None:
        _have = {t["task_id"] for t in _pool_tasks}
        if not only:
            print(f" {BAD} --batch/--suite 过滤后没有剩下任何题目")
            return 2
        _miss = sorted(set(only) - _have)
        if _miss:
            print(f" {BAD} 这些题号不存在：{', '.join(_miss[:5])}" + ("…" if len(_miss) > 5 else ""))
            return 2
    if not _eligible_plan(_pool_tasks, only):
        return 2
    cfg = gated(cfg, a)
    ok = run_slots(cfg, [(cfg.get("base_arm") or "std", r) for r in split_reps(reps, a.slots or len(reps))], split,
                   os.path.join(ROOT, "runs_pre"), only=only, tasks_dir=tdir)
    if ok and run_bench.TEST_ONLY and not a.plan:
        suite = os.path.splitext(os.path.basename(a.suite))[0]
        config_arg = f' --config "{CONFIG}"' if a.config else ""
        print(f"\n作答完成。导出答卷请运行 python bench/exchange.py export --suite {suite}{config_arg} --out ../{suite}.zip")
    return 0 if ok else 1


def cmd_pilot_report(a):
    import pilot
    path = CONFIG if os.path.isfile(CONFIG) else os.path.join(ROOT, "config.example.json")
    cfg = run_bench.load_cfg(path)
    runs = os.path.join(ROOT, "runs_pre")
    with integrity.ledger_lock(os.path.join(ROOT, "runs", "_setup"), "_launch.lock"), \
            integrity.maintenance_lock(runs):
        data = pilot.report(cfg, path, runs, tasks_dir_of(cfg, a), a.suite, a.experiment)
    if a.json:
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
    else:
        pilot.render(data)
    return 2 if data["warnings"] else 0


def cmd_calibrate(a):
    cfg = cfg_load()
    base = cfg.get("base_arm") or "std"
    if is_external_dir(tasks_dir_of(cfg, a)):
        print("外部套件不支持写回内置校准清单，请使用套件自身的选题流程。")
        return 2
    pattern = os.path.join(ROOT, "runs_pre", f"results_{base}_r*.jsonl")
    # 没有 results 时不能把所有题标作 unpiloted 并继续正式跑（审计 P1-3）
    if not glob.glob(pattern):
        print(f" {BAD} runs_pre 里没有 results_{base}_r*.jsonl：先跑 `bench.py pre`，并确认**评分过**"
              "（python bench/bench.py grade --runs runs_pre）。没有预跑结果就没法校准题目、也剔不掉坏题。")
        return 2
    rc = subprocess.call([sys.executable, os.path.join(HERE, "calibrate.py"), "--config", CONFIG,
                          "--tasks", TASKS, "--runs", os.path.join(ROOT, "runs_pre"),
                          "--arm", base, "--repeats", str(cfg.get("pre_repeats", 2)), "--out", os.path.join(ROOT, "manifest", "final_ids.json")]
                         + (["--dry"] if a.dry else ["--apply"])
                         + (["--time-scale", str(cfg["grade_time_scale"])] if cfg.get("grade_time_scale") is not None else [])
                         + (["--experiment", a.experiment] if getattr(a, "experiment", None) else []))
    if rc == 0 and not a.dry:
        cmd_manifest(a)
        rc2 = subprocess.call([sys.executable, os.path.join(HERE, "sample_size.py"),
                               "--calibration", os.path.join(ROOT, "manifest", "final_ids.json")])
        if rc2 != 0:  # 功效估计失败不能吞掉：它决定「这一批数据够不够用来下结论」
            print(f" {WARN} 功效估计（sample_size.py）返回 {rc2}：这不影响已校准的题单，但别忽视")
    return rc


def latest_records(out_dir, arms=None, predicate=None, *, prefer_attempt=False, ambiguous_tags=None, for_resume=False,
                   only_keys=None):
    """先筛选实验与题库，再按作答时间、重评时间取最新记录。"""
    last, owners, ties = {}, {}, {}
    planned_tasks = {k[:2] for k in only_keys} if only_keys is not None else None
    for r in outcomes.ledger_rows(out_dir, prefer_attempt=prefer_attempt):
        if ambiguous_tags is not None:
            outcomes.track_usage_owner(r, owners, ambiguous_tags)
        if arms and r.get("arm") not in arms:
            continue
        if predicate and not predicate(r):
            continue
        item = (r.get("arm"), r.get("task_id"))
        if planned_tasks is not None and item not in planned_tasks:
            continue
        # 同一题的坏遍号无法确定归属，跳过可能导致重复付费。合法的排程外遍次仍可略过。
        k = (*item, outcomes.checked_rep(r))
        if only_keys is not None and k not in only_keys:
            continue
        if for_resume:
            last[k] = outcomes.resume_record(last.get(k), r)
        elif k not in last or outcomes.stamp(r) > outcomes.stamp(last[k]):
            ties.pop(k, None)
            last[k] = r
        elif outcomes.stamp(r) == outcomes.stamp(last[k]):
            if ambiguous_tags is not None:
                ties.setdefault(k, [last[k]]).append(r)
            last[k] = r
    for k, rows in ties.items():
        disputed, conditions = outcomes.tied_evidence(rows)
        disputed.extend(key for key, values in conditions.items() if len(values) > 1)
        if len({outcomes.usage_tag(r) for r in rows}) > 1:
            disputed.append("tag")
        if disputed:
            last[k] = dict(last[k], evidence_disputed=disputed)
    return last


def _kill_eval_containers():
    """仅终止本进程实际启动并登记过的评测容器，绝不扫描或误杀其他评测进程/无关项目的 wk-* 容器。"""
    owned = isolation.owned_containers()
    if not owned or not shutil.which("docker"):
        return 0
    n = 0
    for rid in owned:
        try:
            isolation.docker_kill(rid)
            n += 1
        except Exception:
            isolation.unregister_container(rid)
    return n


atexit.register(_kill_eval_containers)  # 非正常退出时只清理本进程自己启动的评测容器


def stage_summary(cfg, plan, out_dir, only=None, split="main", tasks_dir=None):
    """收尾硬校验：这一轮到底跑成了没有。
    只核对本轮计划内的 (臂, 题, 重复) 集合：每个臂计划项是否全部 ok、有无 provider_error/缺失、上游错误率是否达标。
    任一不达标 → 返回 False（不进入 interim，避免拿历史成功记录或残缺数据充数）。"""
    import request_quality

    if integrity.repair_pending(out_dir):
        print(f" {BAD} 账本修复后仍有记录待核查，请先恢复或确认受影响的记录。")
        return False
    tdir = tasks_dir or TASKS
    _all = run_bench.load_tasks(tdir, split, grader_cmd=cfg.get("external_grader_cmd"))
    plan_tasks = [t for t in _all if only is None or t["task_id"] in only]
    if only is not None:
        print("（筛选运行：只跑 %d 题，对账按这个数算）" % len(plan_tasks))
    is_ext = is_external_dir(tdir)
    want_sha = {t["task_id"]: external_suite.task_fingerprint(t, t.get("_task_dir") or os.path.join(tdir, t["task_id"])) for t in plan_tasks}
    want_src = {t["task_id"]: t.get("source") for t in plan_tasks}
    want_keys = set()
    for entry in plan:
        arm, reps = entry[0], entry[1]
        slot_only = entry[2] if len(entry) > 2 else None
        for rep in reps:
            for t in plan_tasks:
                if slot_only is None or t["task_id"] in slot_only:
                    want_keys.add((arm, t["task_id"], rep))
    if not want_keys:
        print(f" {BAD} 空计划不能通过阶段对账")
        return False
    exp = collections.Counter(arm for arm, _, _ in want_keys)
    experiment_id = (cfg.get("_experiment") or {}).get("id", "legacy")
    ambiguous = set()
    recs = latest_records(out_dir, set(exp), prefer_attempt=run_bench.grading_mode(cfg) != "inline", ambiguous_tags=ambiguous,
                          predicate=lambda r:
                          provenance.experiment_id(r) == experiment_id and _rec_matches_suite(r, want_sha, want_src, is_ext),
                          only_keys=want_keys)
    # 审计 R-07：timeout / exitN 是有效的失败样本（graded=True，续跑不重跑），不是“没跑完”。
    # 原来只把 ok 算完成，计划里出现一个 timeout 阶段就永远返回 1，还提示“补齐”，诱导用户用 retry 挑出失败样本重抽。
    have = collections.Counter(); bad = collections.Counter(); miss = collections.Counter(); other = collections.Counter()
    okc = collections.Counter(); fails = collections.defaultdict(collections.Counter)
    for k in want_keys:
        arm = k[0]
        r = recs.get(k)
        if r is None:
            miss[arm] += 1
            continue
        st = str(r.get("status") or "")
        if outcomes.completed(r):
            have[arm] += 1
            if st == "ok":
                okc[arm] += 1
            else:
                fails[arm][st] += 1
        elif st == "provider_error":
            bad[arm] += 1
        else:
            other[st] += 1
    print("\n== 本轮对账（供应商错误不算答案；timeout/exitN 是有效失败样本，算完成）")
    ok = True
    for arm in sorted(exp):
        arm_ok = (have[arm] == exp[arm] and bad[arm] == 0 and miss[arm] == 0)
        line = f" {OK if arm_ok else BAD} {arm:9s} 完成 {have[arm]}/{exp[arm]}（ok {okc[arm]}"
        if fails[arm]:
            line += "，" + "，".join(f"{k} {v}" for k, v in sorted(fails[arm].items()))
        line += "）"
        if bad[arm]:
            line += f"；provider_error {bad[arm]}"
        if miss[arm]:
            line += f"；缺失 {miss[arm]}"
        print(line)
        ok &= arm_ok
    if other:
        print(f" {WARN} 其它未完成状态（没跑成，不算样本）：" + "，".join(f"{k} {v}" for k, v in other.items()))
    # 失败样本比例按臂比较：差异过大说明某一臂更容易超时/崩溃，这本身就是结论的一部分，提示但不判失败
    thr = float(cfg.get("failure_rate_warn_pp", 10))
    rates = {arm: 100.0 * sum(fails[arm].values()) / max(have[arm], 1) for arm in exp}
    if len(rates) >= 2 and max(rates.values()) - min(rates.values()) > thr:
        print(f" {WARN} 各臂 timeout/exitN 比例差异超过 {thr:g} 个百分点：" +
              "，".join(f"{arm} {v:.1f}%" for arm, v in sorted(rates.items())) +
              "。这是有效数据，不要用 retry 重抽这些样本（会系统性抬高正确率）；先看 _logs/<ID>/stderr.txt 找原因")
    # 上游错误率：按本轮计划项选定的运行 tag/rid 过滤计入门槛；目录历史累计单独展示，避免历史 503 误伤本轮
    plan_tags = set()
    for k in sorted(want_keys & recs.keys()):
        row = recs[k]
        disputed = set(row.get("evidence_disputed", ())) | set(row.get("design_conflicts", ()))
        if cfg.get("_plan"):
            plan_stamp = row.get("plan")
            if (provenance.digest(plan_stamp) != provenance.digest(cfg["_plan"])
                    or request_quality.stage_for(k[0], row) is None):
                disputed.add("plan")
        if disputed:
            print(f" {BAD} {k} 作答证据冲突：{'、'.join(sorted(disputed))}，不能用于正式判定。")
            ok = False
        tag = outcomes.usage_tag(recs[k])
        if tag and "tag" not in disputed:
            plan_tags.add(tag)
    if plan_tags & ambiguous:
        print(f" {BAD} 本轮有 {len(plan_tags & ambiguous)} 个记账标签对应多个作答，无法逐格核对。")
        ok = False
        plan_tags -= ambiguous
    observed_models, responded = set(), set()
    st_plan = collections.Counter()
    st_all = collections.Counter()
    for fp in glob.glob(os.path.join(out_dir, "usage_*.jsonl")):
        if fp.endswith(".errors.jsonl"):
            continue  # 记账失败标记另行核对，不能计入上游状态码统计。
        for u in integrity.iter_jsonl(fp):
            tag = u.get("tag")
            if not isinstance(tag, str) or not tag.strip():
                tag = None
            if "log_write_failed" in u and (tag is None or tag in plan_tags):
                ok = False
                print(f" {BAD} 用量包含本轮或无法归属的补写记录（{os.path.basename(fp)}），须先核对费用")
            code = request_quality.response_status(u)
            st_all[code] += 1
            if tag in plan_tags:
                st_plan[code] += 1
                if request_quality.successful(code):
                    responded.add(tag)
                    model = u.get("resp_model")
                    observed_models.add(model if isinstance(model, str) and model.strip() else None)
    err_markers = sorted(glob.glob(os.path.join(out_dir, "usage_*.errors.jsonl")))
    if err_markers:
        n_err_lines = 0
        for _mp in err_markers:
            try:
                # 只排除能明确指向其他批次的标记。损坏或无标签时仍须人工核对。
                for _, marker in integrity.iter_jsonl_raw(_mp):
                    tag = marker.get("tag") if isinstance(marker, dict) else None
                    if not isinstance(tag, str) or not tag.strip() or tag in plan_tags:
                        n_err_lines += 1
            except OSError as ex:
                print(f" {BAD} 无法核对记账错误标记：{ex}")
                ok = False
        if n_err_lines:
            print(f" {BAD} 记账代理记录了 {n_err_lines} 次用量日志写入失败（{os.path.basename(err_markers[0])} 等）："
                  "有已转发请求未落账，本批用量/费用不可核实，不能进入结论")
            ok = False
    expected = cfg.get("model_version_expected")
    # 实际启动的正式阶段即使未锁别名，也不能拿没有服务端响应的正常退出作为成功。
    if expected or cfg.get("_plan"):
        unconfirmed = sum(1 for k in want_keys if k in recs and recs[k].get("status") == "ok"
                          and outcomes.usage_tag(recs[k]) not in responded)
        if unconfirmed:
            print(f" {BAD} {unconfirmed} 份正常作答缺少可归属的成功响应，无法核实模型 {expected or '版本'}。")
            ok = False
    if (len(observed_models - {None}) > 1 or (cfg.get("_plan") and None in observed_models)
            or (expected and observed_models and observed_models != {expected})):
        print(f" {BAD} 服务端模型未通过核对：本轮 {sorted(m or '未返回' for m in observed_models)}；期望 {expected or '同一版本'}")
        ok = False

    if st_plan:
        tot, errs = request_quality.status_counts(st_plan)
        print(f"   上游（本轮）：{tot} 次请求，非 2xx 或中途断开 {errs} 次（{errs/tot:.2%}）；" +
              "，".join(f"{k}×{v}" for k, v in sorted(st_plan.items(), key=lambda kv: -kv[1])[:4]))
        if not request_quality.rate_ok(tot, errs):
            print(f" {BAD} 上游错误率须低于 {request_quality.ERROR_LIMIT_PERCENT}%，本阶段不能用于正式判定。")
            ok = False
    if st_all and st_all != st_plan:
        tot_all, errs_all = request_quality.status_counts(st_all)
        print(f"   上游（目录累计，不计入本轮门槛）：{tot_all} 次请求，非 2xx 或中途断开 {errs_all} 次（{errs_all/tot_all:.2%}）；" +
              "，".join(f"{k}×{v}" for k, v in sorted(st_all.items(), key=lambda kv: -kv[1])[:4]))
    gp = os.path.join(out_dir, "_gate.jsonl")
    if os.path.exists(gp):
        ev = collections.Counter()
        for g_ in integrity.iter_jsonl(gp):
            ev[g_.get("event")] += 1
        print("   熔断：" + "，".join(f"{k} {v}" for k, v in ev.items()))
    if not ok:
        print(f" {BAD} 这一轮不完整：缺失 / provider_error / 没跑成的运行重跑同一条命令会自动补上，别拿它算结论。"
              "timeout/exitN 是有效样本，不需要也不应该重跑。")
    return ok


def paired_coverage(cfg, out_dir, suite=None, baseline=None, tasks_dir=None, experiment=None,
                    batch=None, platform=None):
    import analyze
    import snapshot

    scope = analyze.report_scope(CONFIG, tasks_dir, suite, batch, platform)
    base = cfg.get("base_arm") or "std"
    analyze.load(out_dir, analyze.PRICE_DEFAULT, scope=scope, experiment=experiment, baseline_arm=base if baseline else None)
    by_arm = dict(analyze.VERSIONED)
    if baseline:
        _, records = snapshot.load_snapshot_versioned(baseline, expected_arm=base)
        records = analyze.scope_records(records, scope)
        analyze.check_baseline_environment(by_arm, records)
        by_arm[base] = records
    names = cfg["stages"]["stage1"].get("arms")
    arms = set(active_arms(cfg, names) if "arms" in cfg else (names or ())) | {base}
    # load 已排除无效记录；timeout/exitN 留在分母中，所有遍次一起核对 grading_id。
    ok = [by_arm.get(arm, {}) for arm in arms]
    with outcomes.grading_scale(cfg.get("grade_time_scale")):
        common = analyze.compatible_items(*ok) if len(ok) >= 2 else set()
    return len(common), len(set(analyze.paired_clusters(common, *ok).values()))


def paired_task_count(cfg, out_dir, suite=None, baseline=None):
    return paired_coverage(cfg, out_dir, suite, baseline)[0]


def cmd_retry(a):
    if a.dry_run:
        return _retry_locked(a)
    with integrity.maintenance_lock(os.path.join(ROOT, a.runs)):
        return _retry_locked(a)


def _retry_locked(a):
    """把指定状态的记录移出结果文件（存 <runs>/_forgotten.jsonl），之后重跑同一条命令会补这些。

    事故恢复入口（2026-11-07 上游 503 风暴烧掉 844 次运行）：
        python bench/bench.py retry --status provider_error --dry-run   # 先看有多少
        python bench/bench.py retry --status provider_error             # 再执行
    审计 R-07：timeout / exitN 是有效的失败样本。把它们清掉重跑 = 挑出失败样本重新抽签，各臂被重抽的次数不同，
    正确率会被系统性抬高。所以默认只清 provider_error；要清 timeout/exitN 必须显式加 --i-know-this-biases，
    重跑后的新记录会带 resampled=<被清掉的次数>，报告能看到。
    注意：provider_error 本身不占位（写了 graded=False，重跑会自动补），所以平时用不到这条命令。"""
    d = os.path.join(ROOT, a.runs)
    status_arg = a.status or "provider_error"
    want = {s_.strip() for s_ in status_arg.split(",") if s_.strip()}
    all_mode = "all" in want
    if all_mode:
        want |= {"crash", "provider_error"}
    def matches(row):
        status = str(row.get("status") or "")
        return status in want or (all_mode and status != "ok")

    # 同一作答在延迟评分后可能改成 work_missing。原始状态决定是否重抽，
    # 单独清掉派生评分既不能恢复工作区，也不应销毁有效作答。
    attempts = sorted(glob.glob(os.path.join(d, "attempts_*.jsonl")))
    results = sorted(glob.glob(os.path.join(d, "results_*.jsonl")))
    originals = {}
    for fp in attempts:
        for row in integrity.iter_jsonl(fp):
            rid = row.get("rid")
            if not rid:
                continue
            identity = (outcomes.attempt_key(row), row.get("task_sha"), row.get("status"))
            if originals.setdefault(rid, identity) != identity:
                print(f" {BAD} 原始作答 {rid} 有多重归属或状态，请先核查。未改动账本。")
                return 2
    jobs, n_att, n_res, rids = [], 0, 0, set()
    biased = 0
    for fp in attempts + results:
        keep, drop = [], []
        for raw, r in integrity.iter_jsonl_raw(fp):
            if not isinstance(r, dict):
                keep.append(raw)
                continue
            rid = r.get("rid")
            hit = matches(r)
            if fp in results and rid in originals:
                key, sha, status = originals[rid]
                selected = matches({"status": status})
                if not hit and not selected:
                    keep.append(raw)
                    continue
                if key != outcomes.attempt_key(r) or (sha and r.get("task_sha") and sha != r["task_sha"]):
                    print(f" {BAD} {rid} 的作答和评分归属不同，请先核查。未改动账本。")
                    return 2
                if hit and not selected:
                    print(f" {BAD} {rid} 原作答状态为 {status}，只移出评分不会补跑。"
                          "请先恢复原归档并运行 grade 补评。未改动账本。")
                    return 2
                hit = selected
            (drop if hit else keep).append(raw)
            if hit:
                if rid:
                    rids.add(rid)
                if not outcomes.no_answer(r):
                    biased += 1
        if drop:
            jobs.append((fp, keep, drop))
            if fp in attempts:
                n_att += len(drop)
            else:
                n_res += len(drop)
    print(f"待清理：attempts {n_att} 条、results {n_res} 条（状态 {sorted(want)}）")
    if biased:
        print(f" {WARN} 其中 {biased} 条是已作答或状态未明的记录（含 timeout/exitN）。清掉重跑可能导致重抽，"
              "会使各臂的比较失真。")
        if not getattr(a, "i_know_this_biases", False):
            print(f" {BAD} 没有改动任何文件。确实要这样做（例如确认是环境故障导致的 exit1）请加 --i-know-this-biases，"
                  "重跑后的记录会带 resampled 计数。")
            return 2
    if not jobs:
        print("没有匹配的记录。")
        return 0
    if a.dry_run:
        print("（--dry-run：没有改动任何文件）")
        return 0
    forg = _archive_records(d, jobs)
    print(f"已移入 {os.path.relpath(forg, ROOT)}。请用原命令加 --plan 核对待作答数。")
    if a.purge_logs:
        n = 0
        for rid in {r for r in rids if r}:
            if not isinstance(rid, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", rid):
                print(f" {WARN} 跳过不规范的日志编号")
                continue
            p = os.path.join(d, "_logs", rid)
            if os.path.isdir(p):
                shutil.rmtree(p, ignore_errors=True); n += 1
        print(f"已删除 {n} 个运行日志目录（--purge-logs）")
    return 0


def cmd_stage(a, which):
    cfg = cfg_load(); plan = []
    stages = cfg.get("stages") or {}
    if which == "stage2" and cfg.get("final_stage") == "stage1":
        print(f" {BAD} final_stage=stage1，不能追加第二阶段；请按预定终点运行")
        return 2
    st = stages.get(which)
    if not isinstance(st, dict):
        print(f" {BAD} 缺少有效的 {which} 阶段配置")
        return 2
    tdir = tasks_dir_of(cfg, a)
    names = st.get("arms")
    if names is not None and (not isinstance(names, list) or not names
                              or any(not isinstance(n, str) or n not in cfg["arms"] for n in names)
                              or len(names) != len(set(names))):
        print(f" {BAD} {which}.arms 需为非空、不重复且已注册的臂名列表")
        return 2
    arms = active_arms(cfg, names)
    start, end, slots = st.get("rep_from"), st.get("rep_to"), st.get("slots_per_arm", 1)
    if (not arms or any(type(v) is not int for v in (start, end, slots))
            or not 0 <= start < end or slots < 1):
        print(f" {BAD} {which} 需要启用的臂、合法遍次范围和正整数 slots_per_arm")
        return 2
    other = stages.get("stage2" if which == "stage1" else "stage1")
    if isinstance(other, dict):
        lo, hi = other.get("rep_from"), other.get("rep_to")
        other_names = other.get("arms")
        shared = {arm for arm in arms if other_names is None or (isinstance(other_names, list) and arm in other_names)}
        if shared and type(lo) is int and type(hi) is int and max(start, lo) < min(end, hi):
            print(f" {BAD} stage1 与 stage2 的遍次重叠：{', '.join(sorted(shared))}，请修正计划后再运行")
            return 2
    for arm in arms:
        for r in split_reps(list(range(start, end)), slots):
            plan.append((arm, r))
    only = suites.load_suite(a.suite)["task_set"] if getattr(a, "suite", None) else None
    split = "all" if only is not None or is_external_dir(tdir) else "main"
    # --only 拼错题号时原来会「✔ ok 0/0」退出 0（审计 P2-2）：空集合 / 未知题号都要报错（无论是否带 --batch）
    split, only = batch_selection(cfg, tdir, split, getattr(a, "batch", None), only)
    _pool_tasks = run_bench.load_tasks(tdir, split, grader_cmd=cfg.get("external_grader_cmd"))
    if not _pool_tasks:
        print(f" {BAD} 题单为空：{tdir}（{split}）")
        return 2
    if only is not None:
        _have = {t["task_id"] for t in _pool_tasks}
        if not only:
            print(f" {BAD} --only/--batch/--suite 过滤后没有剩下任何题目")
            return 2
        _miss = sorted(set(only) - _have)
        if _miss:
            print(f" {BAD} 这些题号不存在：{', '.join(_miss[:5])}" + ("…" if len(_miss) > 5 else ""))
            return 2
    if not _eligible_plan(_pool_tasks, only):
        return 2
    full_ids = only if only is not None else {t["task_id"] for t in _pool_tasks}
    explicit = getattr(a, "only", None)
    if explicit is not None:
        if not explicit or len(explicit) != len(set(explicit)) or not set(explicit) <= full_ids:
            print(f" {BAD} --only 为空、含重复题号或不属于所选套件/批次，拒绝部分执行")
            return 2
        only = set(explicit)
    n_tasks = len(only) if only is not None else len(_pool_tasks)
    print(f"计划 {len(plan)} 组槽（共 {sum(len(r) for _, r in plan)} 个臂×遍）× {n_tasks} 题；"
          f"全局并发上限 {cfg.get('max_parallel', 4)}"
          + (f"（外部套件：{tdir}）" if is_external_dir(tdir) else ""))
    cfg = gated(cfg, a)
    if not cfg.get("final_stage") or "stage1" not in stages:
        print(f" {BAD} 请配置 stage1，并在首次正式作答前设置 final_stage 为 stage1 或 stage2，明确预定停止点。")
        return 2
    stamp = provenance.plan_stamp(cfg, full_ids)
    print(f"正式计划 {provenance.digest(stamp)}：共 {len(full_ids)} 题，终点 {stamp['final_stage']}，"
          f"基准 {stamp['base']}，非劣界 {stamp['margin']:g} 分。")
    out_dir = os.path.join(ROOT, "runs")
    cfg = run_bench.prepare_experiment(dict(cfg, _plan=stamp))
    ok = run_slots(cfg, plan, split, out_dir, only=only, tasks_dir=tdir)
    if not ok or cfg.get("_plan_only"):
        return 0 if ok else 1
    return 0 if stage_summary(cfg, plan, out_dir, only=only, split=split, tasks_dir=tdir) else 1


def cmd_interim(a):
    cfg = cfg_load(); out_dir = os.path.join(ROOT, "runs")
    import analyze

    tdir = tasks_dir_of(cfg, a)
    ext = tdir if is_external_dir(tdir) else None
    n, clusters = paired_coverage(cfg, out_dir, a.suite, a.baseline, ext, getattr(a, "experiment", None),
                                  getattr(a, "batch", None), getattr(a, "platform", None))
    # 演练（bench/mock/rehearse.py）只有十道题，用 DSHB_MIN_PAIRS 放宽；正式跑不要设这个变量
    need = int(os.environ.get("DSHB_MIN_PAIRS") or (10 if getattr(a, "suite", None) in ("quick", "plugin-stress") else 30))
    if n < need:
        print(f" {BAD} 只有 {n} 道题在各臂上都有有效结果（至少要 {need} 道才值得看区间）。")
        print("    先按原套件、批次和配置执行 stage1 --plan 核对缺口；待评答卷用 grade 补评，不要重抽。")
        return 2
    if clusters < analyze.MIN_CLUSTERS:
        print(f" {BAD} 只有 {clusters} 个独立题簇，期中分析至少需要 {analyze.MIN_CLUSTERS} 个。")
        return 2
    print(f"配对任务 {n} 道，独立题簇 {clusters} 个")
    base_arm = cfg.get("base_arm") or "std"
    extra = report_flags(cfg, a)
    return subprocess.call([sys.executable, os.path.join(HERE, "analyze.py"), "--runs", out_dir, "--base", base_arm,
                            "--margin", str(cfg.get("margin", 5)), "--conf", "0.99", "--interim", "--out", os.path.join(ROOT, "interim.md")] + extra)


def report_flags(cfg, args):
    flags = ["--config", CONFIG]
    tdir = tasks_dir_of(cfg, args)
    if is_external_dir(tdir):
        flags += ["--suite-dir", tdir]
    for name in ("suite", "batch", "platform", "baseline", "experiment"):
        value = getattr(args, name, None)
        if value:
            flags += ["--" + name, value]
    return flags


def cmd_report(a):
    cfg = cfg_load(); m = str(cfg.get("margin", 5)); base_arm = cfg.get("base_arm") or "std"
    filt = report_flags(cfg, a)
    dis_path = os.path.join(ROOT, "disagreements.md")
    runs_dir = os.path.join(ROOT, "runs")
    os.makedirs(runs_dir, exist_ok=True)
    json_path = os.path.join(runs_dir, "_report_data.json")
    rc1 = subprocess.call([sys.executable, os.path.join(HERE, "analyze.py"), "--runs", runs_dir, "--base", base_arm,
                     "--margin", m, "--out", os.path.join(ROOT, "report.md"), "--disagreements", dis_path,
                     "--json-out", json_path] + filt)
    if rc1 != 0:   # 子进程失败必须传出去，原来会“报错但退出码 0”
        print(f" {BAD} 报告生成失败（analyze.py 退出码 {rc1}）")
        return 1
    with open(json_path, encoding="utf-8") as f:
        data = json.load(f)
    # 没有全臂交集时仍可有逐臂配对；不要误用上次生成的评分卡。
    skip_card = data["meta"].get("scorecard_n_items") == 0
    if not skip_card:
        rc2 = subprocess.call([sys.executable, os.path.join(HERE, "scorecard.py"), "--runs", runs_dir, "--base", base_arm,
                               "--out", os.path.join(ROOT, "scorecard")] + filt)
        if rc2 != 0:
            print(f" {BAD} 评分卡生成失败（scorecard.py 退出码 {rc2}）")
            return 1
    html_path = os.path.join(ROOT, "report.html")
    html_script = os.path.join(HERE, "html_report.py")
    if os.path.isfile(html_script) and os.path.isfile(json_path):
        hcmd = [sys.executable, html_script, "--data", json_path, "--out", html_path]
        sc_json = os.path.join(ROOT, "scorecard.json")
        if not skip_card and os.path.isfile(sc_json):
            hcmd += ["--scorecard", sc_json]
        rc3 = subprocess.call(hcmd)
        if rc3 != 0:
            print(f" {BAD} 交互式 HTML 报告生成失败（html_report.py 退出码 {rc3}）")
            return 1
    if not data["overview"]:
        print(f" {BAD} 没有可计分的作答，已更新诊断报告：{html_path}。请核对题单与待评记录，不要引用旧评分卡。")
        return 1
    card = "无全臂交集，本轮未生成，请勿使用历史评分卡" if skip_card else os.path.join(ROOT, "scorecard.md")
    print(f"报告：{os.path.join(ROOT, 'report.md')}，交互式报告：{html_path}，分歧诊断：{dis_path}，评分卡：{card}")
    return 0


def cmd_suites(a):
    cfg = cfg_load() if os.path.exists(CONFIG) else {}
    tdir = tasks_dir_of(cfg, a)
    if is_external_dir(tdir):
        ext = external_suite.summarize_dir(tdir, grader_cmd=cfg.get("external_grader_cmd"))
        dims = " / ".join(f"{k}:{v}" for k, v in sorted(ext["dims"].items()))
        print(f"== 外部套件目录：{ext['dir']}")
        print(f"  {ext['name']:15s} {ext['n_tasks']:3d} 题 sha={ext['sha']}  layouts={ext['layouts']}  graders={ext['graders']}")
        print(f"     维度：{dims}")
        print(f"     题号：{', '.join(ext['task_ids'][:12])}" + ("…" if len(ext["task_ids"]) > 12 else ""))
        return 0 if ext["n_tasks"] > 0 else 1
    rows = suites.summarize_suites(ROOT)
    if not rows:
        print("没有找到任何套件（suites/*.json）。")
        return 1
    print("== 精简题单（使用 pre --suite 选择，默认 agent-mini）" if run_bench.TEST_ONLY else
          "== 可用分级套件（用于 pre / stage1 / stage2 / interim / report 的 --suite 参数）")
    for r in rows:
        dims = " / ".join(f"{k}:{v}" for k, v in sorted(r["dims"].items()))
        lics = "，".join(f"{k}:{v}" for k, v in sorted(r["licenses"].items()))
        print(f"  {r['name']:15s} {r['n_tasks']:3d} 题（{r['n_clusters']:2d} 独立簇） sha={r['sha']}")
        if r["description"]:
            print(f"     {r['description']}")
        print(f"     维度：{dims}｜许可：{lics}")
        if r["missing"]:
            print(f"     {BAD} 缺失题号：{r['missing'][:5]}")
    return 0


def cmd_snapshot(a):
    cfg = cfg_load()
    arm = a.arm or cfg.get("base_arm") or "std"
    out = a.out or os.path.join(ROOT, "baselines", f"{arm}.json")
    return subprocess.call([sys.executable, os.path.join(HERE, "snapshot.py"),
                            "--runs", os.path.join(ROOT, a.runs), "--arm", arm, "--out", out] + report_flags(cfg, a))


def cmd_status(a):
    for d in ("runs_smoke", "runs_pre", "runs"):
        p = os.path.join(ROOT, d)
        if not os.path.isdir(p):
            continue
        cnt = {}
        if integrity.repair_pending(p):
            print(f"{d}: 账本修复后待核查，暂不统计。")
            continue
        for r in outcomes.ledger_rows(p):
            c = cnt.setdefault(r["arm"], [0, 0, 0, 0, 0])
            if r.get("grade_status") == "pending":
                c[4] += 1
                continue
            c[0] += 1
            c[1] += int(outcomes.usable(r) and outcomes.normalize(r)["pass"])
            c[2] += bool(r.get("leak_suspect"))
            c[3] += r.get("status") == "leak_blocked"
        pend = sum(v[4] for v in cnt.values())
        if pend:
            print(f"{d}: 还有 {pend} 份答卷待评分（python bench/bench.py grade）")
        lines = []
        for arm, (count, correct, suspect, blocked, pending) in sorted(cnt.items()):
            progress = f"待评分 {pending} 份，已评" if pending else "已跑"
            lines.append(f"{arm} {progress} {count} 次、对 {correct}" + (f"、疑似偷看 {suspect}" if suspect else "")
                         + (f"、自检拦下 {blocked}" if blocked else ""))
        print(f"{d}: " + "；".join(lines))


def cmd_manifest(a=None):
    rows = []
    for tid in sorted(os.listdir(TASKS)):
        p = os.path.join(TASKS, tid, "task.json")
        if os.path.isfile(p):
            if leakcheck.is_link_like(os.path.dirname(p)) or leakcheck.is_link_like(p):
                raise ValueError(f"题目目录或元数据不能是链接 {tid}")
            with open(p, encoding="utf-8") as f:
                t = json.load(f)
            if t.get("task_id") != tid:
                raise ValueError(f"目录名和 task_id 不一致 {tid}")
            rows.append(external_suite.public_manifest_row(t))
    os.makedirs(os.path.join(ROOT, "manifest"), exist_ok=True)
    if getattr(a, "add_workspaces", False):
        _index_new_workspaces(rows)
    with open(os.path.join(ROOT, "manifest", "manifest.jsonl"), "w", encoding="utf-8", newline="\n") as f:
        f.writelines(json.dumps(r, ensure_ascii=False) + "\n" for r in rows)
    cols = ["task_id", "role", "batch", "dimension", "source", "source_id", "stratum", "grader", "license", "timeout_s"]
    with open(os.path.join(ROOT, "manifest", "manifest.csv"), "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    from collections import Counter
    print("题单已更新：", dict(Counter(r.get("role") for r in rows)))


def _index_new_workspaces(rows):
    """补齐新增题目的文件清单，旧题即使被改动也保留原校验值。"""
    from pathlib import Path

    path = Path(ROOT) / "manifest" / "workspace_files.json"
    index = json.loads(path.read_bytes()) if path.is_file() else {}
    issues = []

    def record_issue(kind, rel, detail):
        issues.append((kind, rel, detail))

    for row in rows:
        tid = row["task_id"]
        if tid in index:
            continue
        work = (Path(TASKS) / tid / "workspace").absolute()
        files = {}
        if os.path.lexists(work):  # 纯问答题可以没有工作目录。
            for folder, _, names in leakcheck.safe_walk(work, on_issue=record_issue):
                for name in names:
                    file = Path(folder) / name
                    files[file.relative_to(work).as_posix()] = hashlib.sha256(file.read_bytes()).hexdigest()[:16]
            if issues:
                raise ValueError(f"无法完整登记 {tid} 工作目录 {issues[0]}")
        index[tid] = dict(sorted(files.items()))
    path.write_bytes((json.dumps(dict(sorted(index.items())), ensure_ascii=False, indent=1) + "\n").encode())


def cmd_gpqa(a):
    tok = os.environ.get("HF_TOKEN")
    raw = os.path.join(ROOT, "raw"); os.makedirs(raw, exist_ok=True); dst = os.path.join(raw, "gpqa_diamond.csv")
    if not os.path.exists(dst):
        if not tok:
            print("需要 Hugging Face 令牌：先在 https://huggingface.co/datasets/Idavidrein/gpqa 网页登录并同意条款，"
                  "再到 Settings → Access Tokens 建一个 read 令牌，然后设置环境变量 HF_TOKEN 后重跑。"); return 1
        import urllib.request
        req = urllib.request.Request("https://huggingface.co/datasets/Idavidrein/gpqa/resolve/main/gpqa_diamond.csv",
                                     headers={"Authorization": f"Bearer {tok}"})
        open(dst, "wb").write(urllib.request.urlopen(req, timeout=120).read())
    subprocess.check_call([sys.executable, os.path.join(ROOT, "tools", "build_public.py"), "--raw", raw, "--out", TASKS, "--only", "gpqa_diamond"])
    import answers
    answers.pack(TASKS); cmd_manifest()
    print("GPQA 已加入。注意：GPQA 作者要求不要公开转载题目，tasks/ 目录不要推到公开仓库。")


def main():
    global CONFIG
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None, help="指定配置文件路径（默认仓库根目录 config.json）")
    if not run_bench.TEST_ONLY:
        ap.add_argument("--suite-dir", default=None, help="挂载外部题目套件目录（兼容标准 task.json 与公开/私有办公套件 task_manifest.json）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    commands = ("grade", "forget", "doctor", "setup", "pre", "stage1", "stage2", "interim", "report",
                 "status", "manifest", "gpqa", "calibrate", "smoke", "leakcheck", "retry", "suites", "snapshot", "pilot-report")
    if run_bench.TEST_ONLY:
        import exchange  # 校验后再载入分包支持的题单。
        commands = ("doctor", "setup", "pre", "leakcheck", "suites")
        ap.description = "DSH-Bench 精简测试包，使用 pre 作答，再用 exchange.py export 导出。"
    for name in commands:
        sp = sub.add_parser(name)
        if name == "setup":
            sp.add_argument("--unverified", action="store_true", help="确认使用可写的 Docker profile 做诊断，不发通行证")
        if name == "manifest":
            sp.add_argument("--add-workspaces", action="store_true", help="为新增题目登记工作目录哈希，保留已有题目校验值")
        if not run_bench.TEST_ONLY and name in ("doctor", "setup", "smoke", "pre", "stage1", "stage2", "grade", "forget", "suites", "leakcheck", "calibrate", "interim", "report", "snapshot", "pilot-report"):
            sp.add_argument("--suite-dir", dest="sub_suite_dir", default=None, help="挂载外部题目套件目录")
        if name in ("pre", "smoke", "stage1", "stage2"):
            sp.add_argument("--plan", action="store_true", help="仅作本地预检、统计待作答数，不探测上游、不作答、不评分（需已 setup）")
            sp.add_argument("--max-new", type=int, help="本命令最多新增几份作答（0 只允许复用）；不限制 API 请求、重试次数或金额")
            sp.add_argument("--no-gate", action="store_true", help="跳过启动和运行中的健康探测；仍会真实作答，离线预览请用 --plan")
            sp.add_argument("--unverified", action="store_true",
                            help="没有 setup 全绿记录也开跑（例如 docker 模式做不了保真）；每条记录与报告头会标注 unverified")
        if name == "retry":
            sp.add_argument("--status", default="provider_error",
                            help="要清掉的状态，逗号分隔，退出码精确匹配；all = 除 ok 以外全清（默认 provider_error）。"
                                 "已作答或状态未明（含 timeout/exitN）需 --i-know-this-biases")
            sp.add_argument("--i-know-this-biases", dest="i_know_this_biases", action="store_true",
                            help="确认要清掉 timeout/exitN 这类有效失败样本并重抽（会抬高正确率，记录会带 resampled）")
            sp.add_argument("--runs", default="runs")
            sp.add_argument("--dry-run", action="store_true", help="只报条数，不改文件")
            sp.add_argument("--purge-logs", action="store_true", help="顺手删掉这些运行的 _logs 目录")
        if name == "smoke":
            sp.add_argument("--arms", nargs="+")
        if name == "pre":
            sp.add_argument("--slots", type=int, default=0, help="并行槽数，默认每个重复一个槽")
        if name in ("stage1", "stage2"):
            sp.add_argument("--only", nargs="+", help="只跑这些题号（补遍数用），例如 --only know-mmlupro-10359")
        if run_bench.TEST_ONLY and name == "pre":
            sp.add_argument("--suite", choices=exchange.SUITES, default="agent-mini",
                            help="默认 agent-mini，agent-focus 可补齐到 8 题，agent-v7 独立选跑 4 题")
        elif name in ("pre", "stage1", "stage2", "interim", "report", "snapshot", "pilot-report"):
            sp.add_argument("--suite", required=name == "pilot-report", help="套件名或题单路径（如 agent-v3-pilot / agent-v3 / agent-challenge / v2-core）")
        if name == "pilot-report":
            sp.add_argument("--experiment", help="选择 runs_pre 里的基准臂实验")
            sp.add_argument("--json", action="store_true", help="输出 JSON，始终只读预跑结果，不改题单")
        if not run_bench.TEST_ONLY and name in ("pre", "stage1", "stage2"):
            sp.add_argument("--batch", default=None, help="只跑某一批题（如 base / hard2 / plugin_v1 / agent_v2 / agent_v3 / agent_v4 / agent_v5 / agent_v6 / agent_v7）")
        if name == "grade":
            sp.add_argument("--runs", default=None, help="只评某个目录：runs_smoke / runs_pre / runs；默认三个都评")
            sp.add_argument("--regrade", action="store_true", help="已评过的也重新评（仅限当前套件范围，旧结果自动备份）")
            sp.add_argument("--prefix", nargs="+", help="只评这些题号前缀")
            modes = sp.add_mutually_exclusive_group()
            modes.add_argument("--docker", action="store_true", help="在 --network none 一次性容器内隔离判分")
            modes.add_argument("--host", action="store_true", help="显式选择宿主机判分")
            sp.add_argument("--experiment", help="只评指定的实验标识")
            sp.add_argument("--grader-cmd", default=None, help="外部判分器命令模板（覆盖 config.external_grader_cmd）")
            sp.add_argument("--legacy-unhashed", choices=["auto", "include", "skip"], default="auto",
                            help="缺少 task_sha 的旧记录处理策略：auto / include / skip")
        if name == "forget":
            sp.add_argument("prefix", nargs="+", help="题号前缀，例如 long-chain-")
            sp.add_argument("--runs", default="runs", help="runs 或 runs_pre")
            sp.add_argument("--batch", default=None, help="只作废某一批的题，例如 long-lb2- --batch base 只作废原批长文题")
        if name in ("interim", "report"):
            sp.add_argument("--baseline", default=None, help="加载冻结的基线快照 JSON 作为基准臂")
        if name in ("interim", "report", "snapshot"):
            sp.add_argument("--experiment", help="只读取指定实验，旧记录可用 legacy")
            sp.add_argument("--platform", default=None, help="只统计某个平台：windows / wsl / linux")
            sp.add_argument("--batch", default=None, help="只统计某一批题：base / hard2 / plugin_v1 / agent_v2 / agent_v3 / agent_v4 / agent_v5 / agent_v6 / agent_v7")
        if name == "snapshot":
            sp.add_argument("--runs", default="runs", help="源结果目录（默认 runs）")
            sp.add_argument("--arm", default=None, help="要冻结的基准臂（默认 config.base_arm 或 std）")
            sp.add_argument("--out", default=None, help="输出快照路径（默认 baselines/<arm>.json）")
        if name == "calibrate":
            sp.add_argument("--experiment", help="选择预跑实验，旧记录可用 legacy")
            sp.add_argument("--dry", action="store_true", help="只看结果，不改题单")
    a = ap.parse_args()
    if run_bench.TEST_ONLY and a.cmd == "pre":
        a.suite = os.path.join(ROOT, "suites", a.suite + ".json")
    if a.config is not None:
        CONFIG = os.path.abspath(os.path.expanduser(a.config))
        if not os.path.isfile(CONFIG):
            ap.error(f"--config 指定的文件不存在：{CONFIG}；不会改用默认配置")
    fn = {"grade": cmd_grade, "forget": cmd_forget, "doctor": cmd_doctor, "setup": cmd_setup, "smoke": cmd_smoke, "pre": cmd_pre, "calibrate": cmd_calibrate,
          "stage1": lambda x: cmd_stage(x, "stage1"), "stage2": lambda x: cmd_stage(x, "stage2"), "interim": cmd_interim,
          "report": cmd_report, "status": cmd_status, "manifest": cmd_manifest, "gpqa": cmd_gpqa, "retry": cmd_retry,
          "suites": cmd_suites, "snapshot": cmd_snapshot, "pilot-report": cmd_pilot_report,
          "leakcheck": lambda x: subprocess.call([sys.executable, os.path.join(HERE, "leakcheck.py"), "--tasks", tasks_dir_of(cfg_load() if os.path.exists(CONFIG) else {}, x)])}[a.cmd]
    if a.cmd == "calibrate":
        # --apply 会更新正式题单和角色；不得与共享该题库的作答/设置并行。
        with integrity.ledger_lock(os.path.join(ROOT, "runs", "_setup"), "_launch.lock"), \
                integrity.maintenance_lock(os.path.join(ROOT, "runs_pre")), \
                integrity.maintenance_lock(os.path.join(ROOT, "runs")):
            sys.exit(fn(a) or 0)
    if a.cmd in ("report", "interim", "snapshot"):
        name = getattr(a, "runs", None) or "runs"
        with integrity.maintenance_lock(os.path.join(ROOT, name)):
            sys.exit(fn(a) or 0)
    if a.cmd in ("smoke", "pre", "stage1", "stage2", "setup", "grade"):
        # 共享 profile、DSH_HOME 和明文判分临时目录：不同阶段也不能并行变更。
        with integrity.ledger_lock(os.path.join(ROOT, "runs", "_setup"), "_launch.lock"):
            sys.exit(fn(a) or 0)
    sys.exit(fn(a) or 0)


if __name__ == "__main__":
    main()
