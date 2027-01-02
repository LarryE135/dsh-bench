#!/usr/bin/env python3
"""跑题器（外部 runner）：对一个臂，把每道题 × 每次重复跑一遍 DSH headless，跑完在外部判分、记账。

一般不直接用它，用 bench.py（自动起记账代理、并行跑各臂）。单独调试：
    python run_bench.py --arm std --reps 0 --only know-mmlupro-8263 --proxy-port 8701
（单独跑时需先另开窗口：python usage_proxy.py --port 8701 --log runs/usage_std_r0.jsonl）

每次运行（隔离设计详见 isolation.py 与 docs/design.md 第 5 节）：
  1. 生成随机 ID，工作目录 = <临时目录>/w/<ID>/work，从题目 workspace/ 复制一份干净的；
  2. 组装任务文本（prompting.render，各臂一致）；覆盖层复制成 1.yml、2.yml……，再加本次运行层
     （模型请求指向记账代理、会话/存储写到本次专属目录 → 每次都是全新会话，也看不到以前的会话）；
  3. 环境变量清洗 + 断网变量；启动前泄漏自检（任务文本、目录树、环境变量、命令行、覆盖层），命中就不跑；
  4. 启动 DSH（env 模式直接起进程；docker 模式起一次性容器）；超时连同子进程/容器一起结束；
  5. 外部判分（答案平时混淆打包，判分时才临时解出）；记账按随机 ID 打标签；
  6. 结果写 runs/results_<臂>_r<首个重复号>.jsonl；ID→(臂,题,第几次) 只记在 runs/_map.jsonl；
     DSH 事件流、stderr、会话记录移到 runs/_logs/<ID>/，供事后复查。
"""
import argparse, secrets, glob, json, os, random, re, shutil, signal, stat, subprocess, sys, threading, time, traceback, urllib.request
from winjob import WinJob
import events, external_suite, handoff, integrity, isolation, leakcheck, outcomes, prompting, provenance

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
TEST_ONLY = os.path.isfile(os.path.join(ROOT, "distribution.json"))
if not TEST_ONLY:
    import grade
ACTIVE = set()  # 正在运行的 DSH 进程（bench.py 收到 Ctrl+C 时用来结束它们）
INTERRUPTED = set()  # 被中断收尾 kill_tree 掉的进程 pid（审计 R-02：Windows 上 taskkill /F 的退出码是 1，不能靠退出码判断）
TAG_TOKENS = {}  # 记账代理端口 -> /__tag 令牌（审计 R-08；bench.py 起代理时登记）
PROXIES = {}  # 记账代理端口 -> 本地 server 对象（审计 RT-07：run_slot 在新作答前检查 fatal/log_errors）
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 访问本机代理时绕过系统代理（开着 Clash 等工具时 urllib 会把 127.0.0.1 也转出去）

# 供应商侧不可用必须和“这一臂没答出来”分开。
# 2026-11-07 stage1 被 wb-proxy 账户池打空烧掉 844/990 次：exactly 这些错误的特征串（503 / 429 / 账户池耗尽），
# 当时统统记成 exit1 并当成失败样本，等于把上游故障算成模型能力差异。现在单独记 provider_error。
PROV_RX = re.compile(r"PI_AI_ERROR|Provider finish_reason: error|too many requests|no usable account|\"status\"\s*:\s*(?:429|5\d\d)")
GATE = None  # bench.py 注入的熔断/并发控制器（有 wait() 与 paused_total 属性）；单独跑 run_bench.py 时为 None


def gate_wait():
    if GATE is not None:
        return GATE.wait()


def gate_done():
    if GATE is not None:
        try:
            GATE.done()
        except Exception:
            pass


def gate_note(ok):
    """把“这一跑是不是供应商错误”告诉熔断器，用来判断要不要降并发。"""
    if GATE is not None:
        try:
            GATE.note(ok)
        except Exception:
            pass


def proxy_fatal(port):
    """审计 RT-07：记账代理是否已因日志写失败进入 fatal（停止新作答；已转发请求保留待补救）。"""
    srv = PROXIES.get(port)
    return bool(getattr(srv, "fatal", False)) if srv is not None else False


def read_tail(path, limit=2000):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()[-limit:]
    except OSError:
        return ""


def provider_failure(ev_path, err_path):
    """仅用 CLI 终态错误和旧版 stderr 判断，不让题面、工具输出或回答触发重抽。"""
    final = None
    for e in events.iter_jsonl(ev_path):
        if e.get("type") in ("final", "error"):
            final = e
    if final is not None:
        reason = final.get("reason") if final.get("type") == "final" else final
        if not isinstance(reason, dict) or (final.get("type") == "final" and reason.get("kind") != "error"):
            return None
        error = reason.get("error")
        if isinstance(error, dict):
            code = error.get("code")
            status = error.get("status")
            if code == "TRANSPORT" or code == "RATE_LIMITED" or str(status) == "429" or re.fullmatch(r"5\d\d", str(status)):
                return f"{code or 'provider'} status={status or '-'}"
            if status is not None:
                return None  # 400 等非瞬时错误；不能凭错误说明中的数字/片段重试。
            if (code == "MALFORMED_RESPONSE" and
                    error.get("message") == "DeepSeek Messages stream: message_stop without settled blocks and stop reason"):
                # The stream ended before its content blocks were closed. Do not retry model output errors.
                return code + ": " + error["message"]
            text = f"{code or ''}: {error.get('message') or ''}"
        elif isinstance(error, str):
            text = error
        else:
            return None
        return text[:200] if PROV_RX.search(text) else None
    return next((line.strip()[:200] for line in read_tail(err_path).splitlines() if PROV_RX.search(line)), None)


def prov_code_of(text):
    m = re.search(r"\b(429|5\d\d)\b", text or "")
    return int(m.group(1)) if m else None


def t_sleep(sec, stop=None):
    """可被打断的退避睡眠；stop 置位时提前返回。"""
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if stop is not None and stop.is_set():
            return
        time.sleep(min(2.0, max(0.0, end - time.monotonic())))


def load_cfg(path):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise SystemExit(f"配置 {path} 有重复键 {k}，请只保留一个值")
            obj[k] = v
        return obj

    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f, object_pairs_hook=unique)
    except (OSError, ValueError) as ex:
        raise SystemExit(f"不能读取配置 {path}：{ex}") from ex
    if not isinstance(cfg, dict) or any(k in cfg for k in ("_experiment", "_docker_image", "_pending", "_plan")):
        raise SystemExit("配置必须是 JSON 对象，不得填写 runner 的内部运行字段")
    cfg["_dir"] = os.path.dirname(os.path.abspath(path))
    return cfg


def resolve_dsh(cfg):
    """找到能直接用 subprocess 启动的 dsh 命令（列表形式，不经过 shell）。
    Windows 上 npm 装的 dsh 是 dsh.cmd 包装脚本：经 cmd.exe 传多行题面会被截断、引号会被吃掉，
    所以这里读 npm 包的 package.json 找到真正的入口 JS，改用 `node 入口.js` 启动。"""
    if cfg.get("dsh_command"):
        return list(cfg["dsh_command"])
    exe = shutil.which("dsh")
    if not exe:
        raise SystemExit("找不到 dsh 命令：请先 npm i -g @deepseek-ai/dsh，或在 config.json 里写 dsh_command")
    if os.name == "nt" and exe.lower().endswith((".cmd", ".bat", ".ps1")):
        pkg = os.path.join(os.path.dirname(exe), "node_modules", "@deepseek-ai", "dsh")
        try:
            meta = json.load(open(os.path.join(pkg, "package.json"), encoding="utf-8"))
            b = meta.get("bin"); b = b if isinstance(b, str) else (b or {}).get("dsh") or next(iter((b or {}).values()))
            return [shutil.which("node") or "node", os.path.normpath(os.path.join(pkg, b))]
        except Exception as ex:
            raise SystemExit(f"无法从 {exe} 找到 dsh 的入口 JS（{ex}）。请在 config.json 写 dsh_command，例如 "
                             "[\"node\", \"C:/Users/你/AppData/Roaming/npm/node_modules/@deepseek-ai/dsh/<bin>.js\"]")
    return [exe]


def kill_tree(p, interrupted=False):
    """超时后连同 DSH 拉起的子进程（shell、node、python）一起结束，避免残留进程占 CPU、改文件。
    interrupted=True：这是 Ctrl+C / SIGTERM / 关窗口的收尾，先登记，run_proc 据此记 interrupted 而不是 exitN。"""
    if interrupted:
        INTERRUPTED.add(p.pid)
    try:
        if getattr(p, "_job", None):
            p._job.terminate()
        elif os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(p.pid, signal.SIGKILL)
    except Exception:
        pass


class LaunchError(OSError):
    """Only raised when the command could not have started."""


def _spawn(cmd, cwd, env, out_path, err_path):
    # CREATE_SUSPENDED keeps even fast launchers inside the job from their first instruction.
    kw = ({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | 0x00000004}
          if os.name == "nt" else {"start_new_session": True})
    try:
        with open(out_path, "wb") as fo, open(err_path, "wb") as fe:
            p = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=fo, stderr=fe, **kw)
    except (OSError, ValueError) as ex:
        raise LaunchError(str(ex)) from ex
    if os.name == "nt":
        p._job = WinJob()
        try:
            p._job.start(p)
        except Exception as ex:
            p.kill()
            p.wait()
            p._job.close()
            raise LaunchError(str(ex)) from ex
    return p


def _finish_tree(p):
    if os.name == "nt":
        p._job.finish()
        p.wait()
        return
    # start_new_session gives the child its own group. Its leader may already have exited.
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    p.wait()
    until = time.monotonic() + 3
    while True:
        try:
            os.killpg(p.pid, 0)
        except ProcessLookupError:
            return
        if time.monotonic() >= until:
            raise OSError("DSH 进程组未确认退出，停止后续作答")
        time.sleep(.01)


def run_proc(cmd, cwd, env, timeout, out_path, err_path, on_timeout=None, stop=None):
    p = _spawn(cmd, cwd, env, out_path, err_path)
    ACTIVE.add(p)
    try:
        # 审计 R-13：主线程 stop.set() 之后才遍历 ACTIVE；worker 可能刚过了外面的 stop 检查、还没 Popen。
        # 先登记到 ACTIVE 再查一次 stop：两边总有一边能看到对方，不会留下孤儿 DSH。
        if stop is not None and stop.is_set():
            kill_tree(p, interrupted=True)
        rc = p.wait(timeout=timeout)
        # 中断收尾杀掉的进程不是模型的错：既不能判「答错」，也不能让续跑跳过它（审计 P1-1）。
        # SIGKILL/SIGTERM 也可能来自系统或外部进程，只有主动收尾或显式停止才允许按中断补跑。
        if p.pid in INTERRUPTED or (stop is not None and stop.is_set()):
            return "interrupted"
        return "ok" if rc == 0 else f"exit{rc}"
    except subprocess.TimeoutExpired:
        if on_timeout:
            on_timeout()
        kill_tree(p); p.wait()
        if p.pid in INTERRUPTED or (stop is not None and stop.is_set()):
            return "interrupted"
        return "timeout"
    finally:
        try:
            _finish_tree(p)
        finally:
            ACTIVE.discard(p)
            INTERRUPTED.discard(p.pid)


def events_summary(path, session_dir=None):
    """读 DSH --json 事件流与会话日志：正常结束、token 核对、工具级耗时、裁切返工与真实压缩归因。"""
    return events.summarize_run(path, session_dir)


def tag(port, value, route=None):
    if value and route is None:
        route = "/" + secrets.token_hex(16)
    try:
        hdrs = {"Content-Type": "application/json"}
        if TAG_TOKENS.get(port):
            hdrs["X-Tag-Token"] = TAG_TOKENS[port]
        req = urllib.request.Request(f"http://127.0.0.1:{port}/__tag", data=json.dumps({"tag": value, "route": route}).encode(),
                                     method="POST", headers=hdrs)
        with LOCAL.open(req, timeout=5) as response:
            if response.status != 204:
                raise OSError(f"HTTP {response.status}")
            return route
    except Exception as ex:
        if value is not None:
            raise ConnectionError(f"记账代理未确认答卷标签，未启动 DSH：{ex}") from ex
        print("  ! 记账代理未确认清除标签：", ex)


CALIBRATION_PENDING = ".calibration-pending"


def check_calibration(tdir):
    pending = os.path.join(tdir, CALIBRATION_PENDING)
    if os.path.lexists(pending):
        raise SystemExit(f"题单校准尚未完成，请等待写回结束。若进程已退出，请核对 {pending} 中的备份、"
                         "各题角色与正式题单，恢复一致后再移走该目录。")


def load_tasks(tdir, split, grader_cmd=None):
    check_calibration(tdir)
    return external_suite.load_tasks_from_dir(tdir, split=split, grader_cmd=grader_cmd)


def leak_patterns():
    """事后筛查：模型的事件流/会话里出现这些，说明它碰到了 runner 侧的东西。"""
    pats = [re.escape(os.path.abspath(ROOT)), re.escape(os.path.abspath(ROOT).replace("\\", "/")),
            r"_answers\.bin", r"[\\/]hidden[\\/]", r"answer\.json", r"expected\.json", r"golden\.xls", r"_map\.jsonl", r"task\.json"]
    return re.compile("|".join(pats), re.I)


# 审计 R-11：事后筛查的盲区。① 只认 <work_root|state_root>/<12hex> 绝对路径，`ls ../..`、`find .. -name ANSWER.txt`
# 这类相对路径抓不到；② 每个文件只看最后 2 MB。现在：别的运行的随机 ID（从 _map.jsonl 取，排除自己）裸出现也算；
# 越过两层 .. 去找答卷文件名、或列两层以上父目录也算；文件按块全量扫。
ANSWER_NAMES = ("ANSWER.txt", "output.xlsx")  # prompts/*.md 里规定的交付文件名
_SEP = r"(?:\\{1,2}|/|\\/)"  # 事件流是 JSON：Windows 反斜杠会被转义成两个
PARENT_RX = re.compile(
    r"\.\.%s\.\.%s(?:[^\s\"'<>|]*?%s)?(?:%s)(?![\w.])" % (_SEP, _SEP, _SEP, "|".join(re.escape(n) for n in ANSWER_NAMES))
    + r"|\b(?:find|ls|dir|tree|gci|Get-ChildItem)\b[^\n\"]{0,60}?(?<![\w.])\.\.%s\.\.(?![\w.])" % _SEP, re.I)
HEX12_RX = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{12}(?![0-9a-fA-F])")
SCAN_CHUNK = 4 << 20


def known_rids(out_dir):
    return {m.get("rid") for m in integrity.iter_jsonl(os.path.join(out_dir, "_map.jsonl")) if m.get("rid")}


def post_scan(paths, rid, patterns, other_rids=(), max_files=20000, max_bytes=256 * 1024 * 1024):
    """按块扫完每个文件（块之间重叠 4 KB，跨块的命中也抓得到）。返回第一处命中的说明，没有返回 None。
    审计 RT-02：只扫描真实普通文件（lstat 拒绝符号链接/junction/设备），并限制文件数与总字节数。"""
    other = set(other_rids) - {rid}
    files_seen = 0
    bytes_seen = 0
    for pth in paths:
        try:
            files_seen += 1
            if files_seen > max_files:
                return f"扫描文件数超过上限 {max_files}：拒绝继续扫描"
            lst = os.lstat(pth)
            if isolation.is_link_like(pth, lst) or not stat.S_ISREG(lst.st_mode):
                continue
            if bytes_seen + int(lst.st_size) > max_bytes:
                return f"扫描字节数超过上限 {max_bytes}：拒绝继续扫描"
            bytes_seen += int(lst.st_size)
            with open(pth, "rb") as f:
                tail = ""
                while True:
                    b = f.read(SCAN_CHUNK)
                    if not b:
                        break
                    text = tail + b.decode("utf-8", "replace")
                    for rx in patterns:
                        m = rx.search(text)
                        if m:
                            return f"{os.path.basename(pth)}: {m.group(0)[:120]}"
                    if other:
                        for m in HEX12_RX.finditer(text):
                            if m.group(0) in other:
                                return f"{os.path.basename(pth)}: 别的运行的 ID {m.group(0)}"
                    tail = text[-4096:]
        except OSError:
            continue
    return None


def preflight(prompt, wdir, env, cmd, patches, keep_keys=None, kit=None):
    """启动前泄漏自检：任何一处命中关键词都不启动（被测模型一个字也看不到）。"""
    found = []
    leakcheck.hits(prompt, "prompt", found)
    leakcheck.hits(os.path.abspath(wdir), "path:<工作目录>", found)
    # 审计 RT-02/RT-03：安全遍历工作区（不跟随链接/越界/自环/上限都计入命中）并扫描文件内容（含 xlsx/docx 解包 XML），
    # 与 setup 的 leakcheck.py 使用同一套硬词（_answers.bin、hidden/tests.json 等）。
    try:
        nodekit = None
        if kit:
            if isolation.is_link_like(kit["dir"]) or isolation.tree_fingerprint(kit["dir"]) != kit["fp"]:
                found.append({"where": "scan:node_modules", "term": "UNSAFE_LINK", "context": "工具包指纹变化"})
            else:
                nodekit = kit["dir"]
        leakcheck.scan_dir(wdir, found, label_root=False, nodekit=nodekit)
    except OSError as ex:
        found.append({"where": "path:<工作目录>", "term": "UNREADABLE", "context": repr(ex)[:120]})
    ignore_keys = set(isolation.KEEP_ENV) | set(keep_keys or ())
    leakcheck.scan_env({k: v for k, v in env.items() if k not in ignore_keys}, found)
    for a in cmd:
        if a != prompt:
            leakcheck.hits(a, "launch:argv", found)
    for p in patches:
        leakcheck.hits(open(p, encoding="utf-8").read(), f"launch:{os.path.basename(p)}", found)
    return found


def grading_mode(cfg):
    if TEST_ONLY:
        return "manual"
    m = str(cfg.get("grading", "after")).lower()
    return m if m in ("after", "manual", "inline") else "after"


def prepare_experiment(cfg):
    """探测本次实际启动器版本，并冻结多槽共用的实验标识。"""
    if cfg.get("_experiment"):
        return cfg
    prepared = dict(cfg)
    docker = cfg.get("isolation", "env") == "docker"
    env = None
    if docker:
        image = isolation.docker("image", "inspect", "--format", "{{.Id}}", isolation.IMAGE, check=True).stdout.strip()
        launcher_id = image
        prepared["_docker_image"] = image
        command = ["docker", "run", "--rm", "--network", "none", image, "dsh"]
    else:
        command = resolve_dsh(cfg)
        runtime = shutil.which(command[0]) or command[0]
        launcher_id = provenance.digest([
            provenance.file_digest(arg) if os.path.isfile(arg) else str(arg) for arg in [runtime, *command[1:]]
        ])
        env = isolation.clean_env(cfg, isolation.dsh_home(cfg), leakcheck.RX)
    try:
        result = subprocess.run(command + ["--version"], env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace", timeout=20)
        version = (result.stdout or result.stderr).strip()[:240] if result.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        version = None
    prepared["_experiment"] = provenance.experiment(cfg, version or None, launcher_id)
    return prepared


def stage_workspace(task, tdir, wdir, docker, cfg=None):
    """准备工作目录。env 模式 JS 题返回本次挂的 nodekit 信息（核对篡改用），其余返回 None。"""
    external_suite.stage_workspace(task, tdir, wdir)
    if task["grader"] == "polyglot_javascript":
        if os.path.lexists(os.path.join(wdir, "node_modules")):
            raise ValueError("JS 工作目录已包含 node_modules，不能挂载本次工具包")
        if not docker:
            cache, _ = grade.js_cache(os.path.join(tdir, "workspace", "package.json"))
            src = os.path.join(cache, "node_modules")
            kit_dir, kit_fp, src_fp = isolation.agent_nodekit(cfg or {}, src)  # 审计 R-04：挂只读副本，不挂判分侧原件
            isolation.link_node_modules(wdir, kit_dir)
            return {"src": src, "dir": kit_dir, "fp": kit_fp, "src_fp": src_fp}
    return None


def forgotten_counts(out_dir, arm_name, experiment_id, want_sha):
    """同一格的作答与评分只计一次；旧记录缺实验或指纹时保守保留重抽标记。"""
    c = {}
    for r in integrity.iter_jsonl(os.path.join(out_dir, "_forgotten.jsonl")):
        tid = r.get("task_id")
        if r.get("arm") != arm_name or not r.get("rid") or tid not in want_sha:
            continue
        if provenance.experiment_id(r) not in ("legacy", experiment_id):
            continue
        if r.get("task_sha") and r["task_sha"] != want_sha[tid]:
            continue
        if outcomes.no_answer(r):
            continue  # 没有形成有效作答，补跑不是重抽。
        c.setdefault((tid, outcomes.checked_rep(r)), set()).add(r["rid"])
    return {k: len(v) for k, v in c.items()}


def run_slot(cfg, arm_name, reps, split, tasks_dir, out_dir, proxy_port, only=None, dry_run=False, log=print, stop=None):
    """一个“槽”= 一个臂 + 一组重复号 + 一个记账代理端口，题目串行跑。返回本槽跑了几次。"""
    cfg = prepare_experiment(cfg)
    experiment = cfg["_experiment"]
    os.makedirs(out_dir, exist_ok=True)
    mode = cfg.get("isolation", "env"); docker = mode == "docker"
    # 测试与评分隔离。grading = after（默认，整段跑完再统一评分）/ manual（只跑不评，之后手动 grade，可换机器评）/ inline（旧行为，跑完一题马上评）。
    # 非 inline 时，本阶段只写“作答记录” attempts_*.jsonl，不解答案、不调判分器；评分由 grade_runs.py 单独完成，写 results_*.jsonl。
    deferred = grading_mode(cfg) != "inline"
    if docker and not deferred:
        raise SystemExit("Docker 作答需设置 grading=after 或 grading=manual")
    res_path = os.path.join(out_dir, f"{'attempts' if deferred else 'results'}_{arm_name}_r{reps[0]}_p{proxy_port}.jsonl")  # 每个槽一个文件，避免并发写同一文件
    map_path = os.path.join(out_dir, "_map.jsonl")
    tasks = load_tasks(tasks_dir, split, grader_cmd=cfg.get("external_grader_cmd"))
    if only is not None:
        tasks = [t for t in tasks if t["task_id"] in only]
    is_ext = os.path.abspath(tasks_dir) != os.path.abspath(os.path.join(ROOT, "tasks"))
    want_sha = {t["task_id"]: external_suite.task_fingerprint(t, t.get("_task_dir") or os.path.join(tasks_dir, t["task_id"])) for t in tasks}
    want_src = {t["task_id"]: t.get("source") for t in tasks}
    latest = {}
    mismatch_warned = set()
    skipped_experiment = 0
    out_of_scope = 0
    planned = {(tid, rep) for tid in want_sha for rep in reps}
    for r in outcomes.ledger_rows(out_dir, prefer_attempt=True, arm=arm_name):
        if provenance.experiment_id(r) != experiment["id"]:
            skipped_experiment += 1
            continue
        rtid = r.get("task_id")
        if rtid not in want_sha:
            continue
        rsha = r.get("task_sha")
        if rsha:
            if rsha != want_sha[rtid]:
                if rtid not in mismatch_warned:
                    mismatch_warned.add(rtid)
                    log(f"  ! 续跑核对：{rtid} 已有旧记录但题面/输入指纹不同（{rsha} != {want_sha[rtid]}），将按当前题目重跑")
                continue
        elif is_ext or (want_src.get(rtid) and r.get("source") and r.get("source") != want_src.get(rtid)):
            if rtid not in mismatch_warned:
                mismatch_warned.add(rtid)
                log(f"  ! 续跑核对：{rtid} 存在无指纹的旧记录（跨外部套件/不同题源），将按当前题目重跑")
            continue
        key = (rtid, outcomes.checked_rep(r))
        if key not in planned:
            out_of_scope += 1
            continue
        latest[key] = outcomes.resume_record(latest.get(key), r)
    # 补评不是重新作答；inline 也不能为修复判分故障再次抽样。
    done = {k for k, r in latest.items() if outcomes.completed(r) or r.get("status") == "work_missing"}
    if skipped_experiment:
        log(f"  ! 续跑仅复用实验 {experiment['id']} 的记录，略过其它实验或归属未知的 {skipped_experiment} 条记录")
    if out_of_scope:
        log(f"  ! 排程外记录 {out_of_scope} 条已忽略（不属于本槽的题或遍次，仅留账诊断，不影响本次启动）")
    prof = isolation.profile_of(cfg, arm_name); home = isolation.dsh_home(cfg, docker)
    env = isolation.clean_env(cfg, home, leakcheck.RX); dsh = None if docker else resolve_dsh(cfg)
    wroot, sroot = isolation.work_root(cfg), isolation.state_root(cfg); LEAK = leak_patterns(); n = 0
    resampled = forgotten_counts(out_dir, arm_name, experiment["id"], want_sha)
    unverified = bool(cfg.get("_unverified"))
    pending = cfg.get("_pending")
    halt = cfg.get("_halt_new")
    # 固定计划和本次实际启动的分片分别留证。异常记录也参与续跑核对。
    execution = {"max_parallel": max(1, int(cfg.get("max_parallel", 4))) if GATE is not None else 1,
                 "slots_per_arm": cfg.get("_slots_per_arm", 1), "slot_shards": cfg.get("slot_shards", 1),
                 "active_shards": cfg.get("_active_shards", 1)}
    for rep in reps:
        order = tasks[:]; random.Random(f"{cfg['seed']}-order-{rep}").shuffle(order)  # 每轮题序随机，各臂用同一个随机序
        if cfg.get("stagger_arms", True) and order:
            # 各臂在同一序列上错开起点。否则各臂几乎同时做同一道题——env 模式下读权限不受限，
            # 一个臂能在隔壁目录看到另一个臂正在写的答案；同一时刻的相同前缀也会互相“预热”模型接口的缓存。
            arms = list(cfg["arms"]); k = arms.index(arm_name) * len(order) // max(1, len(arms))
            order = order[k:] + order[:k]
        for t in order:
            rid = wdir = sdir = ldir = None  # 每题重置，出错时不会把上一题的目录/ID 当成这一题的
            retried = 0; prov_code = None; prov_msg = ""  # 供应商不可用的重试与证据
            if (stop is not None and stop.is_set()) or (halt is not None and halt.is_set()):
                return n
            if proxy_fatal(proxy_port):
                log(f"  ✘ [{arm_name} r{rep}] 记账代理日志写入失败（fatal），停止新作答；已转发请求保留待补救")
                if halt is not None:
                    halt.set()
                return n
            tid = t["task_id"]
            if (tid, rep) in done:
                continue
            if pending is not None and (arm_name, tid, rep, want_sha[tid]) not in pending:
                continue  # 预算检查后不因题库或断点变化擅自增加作答
            status = None
            followup = paired_answer = paired_info = None
            submitted = saved = False
            try:
                rid = isolation.new_id(); tdir = t.get("_task_dir") or os.path.join(tasks_dir, tid)
                # 每题独占一层父目录：原来是 <tmp>/w/<rid>，所有 run 互为兄弟目录 —— env 模式下读权限不受限，
                # 一句 `ls ..` 就能看到别的臂/别的遍已经写好的 ANSWER.txt / output.xlsx（P0-1）。
                wdir = os.path.join(wroot, rid, "work")
                sdir, ldir = os.path.join(sroot, rid), os.path.join(out_dir, "_logs", rid)
                kit = stage_workspace(t, tdir, wdir, docker, cfg); os.makedirs(ldir, exist_ok=True)
                integrity.append_jsonl(map_path, {"rid": rid, "arm": arm_name, "task_id": tid, "task_sha": want_sha[tid],
                                                  "rep": rep, "experiment_id": experiment["id"], "ts": time.time()})
                route = "/" + secrets.token_hex(16)
                if docker:
                    base_url, sess, store = isolation.base_url(cfg, proxy_port, True, route), isolation.C_STATE + "/s", isolation.C_STATE + "/t"
                else:
                    base_url, sess, store = isolation.base_url(cfg, proxy_port, False, route), os.path.join(sdir, "s"), os.path.join(sdir, "t")
                patches = isolation.materialize_patches(cfg, arm_name, sdir, base_url, sess, store)
                prompt = prompting.render(t)
                followup = prompting.revision(t)
                if docker:
                    cmd = isolation.docker_cmd(cfg, rid, prof, wdir, sdir, patches, env, prompt,
                                               javascript=t["grader"] == "polyglot_javascript",
                                               net=isolation.net_for_port(proxy_port))
                    run_env = isolation.docker_cli_env(cfg, env)  # 密钥只在 docker CLI 进程环境里（审计 R-14）
                else:
                    cmd = dsh + ["--profile", prof] + sum((["--patch", p] for p in patches), []) + ["--json", prompt]
                    run_env = env
                # 臂自己的覆盖层（例如 v3 规则原文）是对照臂的“处理”本身，按插件原样交给模型，不参与拦截；公共层和本次运行层要查
                n_common = len(cfg.get("common_patches", []))
                checks = preflight(prompt, wdir, env, cmd, patches[:n_common] + patches[-1:], keep_keys=isolation.keep_env_keys(cfg), kit=kit)
                if followup:
                    leakcheck.hits(followup, "prompt:revision", checks)
                leaks = leakcheck.filter_allowed(tid, checks, leakcheck.load_allow(tasks_dir))
                ev_path, err_path = os.path.join(ldir, "events.jsonl"), os.path.join(ldir, "stderr.txt")
                t0 = time.time()
                # 审计 R-03：wall_s 只算最后一次真正跑 DSH 的时间；熔断排队、供应商退避、之前失败的尝试分开记
                queue_s = backoff_s = 0.0; attempts_wall = []; attempt_windows = []; wall = 0.0
                if leaks:
                    status = "leak_blocked"
                    json.dump(leaks, open(os.path.join(ldir, "preflight_leaks.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
                    log(f"  ✘ 泄漏自检命中，跳过：{tid} → {leaks[0]['where']} “{leaks[0]['term']}”（详见 _logs/{rid}/preflight_leaks.json）")
                elif dry_run:
                    status = "dry"
                else:
                    tag(proxy_port, rid, route)  # 必须先由本槽记账代理确认，不能带着上份答卷的标签作答
                    # 供应商抖动（503/429/账户池耗尽）不是这一臂答不出来，不能当失败样本。
                    # 先按 provider_retry 退避重试（每次重来都换一份干净工作目录），仍失败才记 provider_error。
                    max_retry = int(cfg.get("provider_retry", 3)); backoff = [30, 90, 180]
                    while True:
                        q0 = time.monotonic()
                        permitted = gate_wait()  # 熔断期间在这里排队，不白白烧运行
                        queue_s += time.monotonic() - q0
                        if permitted is False or (stop is not None and stop.is_set()) or (halt is not None and halt.is_set()):
                            status = "interrupted"
                            break
                        if docker:
                            isolation.register_container(rid)
                        # 日志窗口需要真实时间戳；所有时长用单调钟，避免校时或 WSL 时钟漂移造成负值。
                        a0 = time.time()
                        started = time.monotonic()
                        try:
                            def invoke(argv, seconds, out, err):
                                nonlocal submitted
                                previous = submitted
                                submitted = True  # 保守处理已启动后的异常，第二阶段启动失败仍保留第一份答卷。
                                try:
                                    return run_proc(argv, wdir, run_env, seconds, out, err,
                                                    on_timeout=(lambda: isolation.docker_kill(rid)) if docker else None, stop=stop)
                                except LaunchError:
                                    submitted = previous
                                    raise

                            if followup:
                                status, paired_answer, paired_info = handoff.run_pair(
                                    invoke, cmd, wdir, t["timeout_s"], ev_path, err_path, followup, stop)
                            else:
                                status = invoke(cmd, t.get("timeout_s", 1200), ev_path, err_path)
                        finally:
                            wall = time.monotonic() - started
                            attempts_wall.append(round(wall, 1))
                            attempt_windows.append([round(a0, 3), round(time.time(), 3)])
                            if docker:
                                isolation.unregister_container(rid)
                        if stop is not None and stop.is_set():  # 审计 R-02：中断时不管退出码是什么都不算样本
                            status = "interrupted"
                            break
                        if status != "exit1":
                            break
                        suffix = ".revision" if paired_info and len(paired_info["phases"]) == 2 else ""
                        ptext = provider_failure(ev_path + suffix, err_path + suffix)
                        if not ptext:
                            break
                        if retried >= max_retry:
                            status = "provider_error"
                            prov_code = prov_code_of(ptext)
                            prov_msg = ptext
                            break
                        retried += 1
                        gate_done()  # 退避和重建工作目录期间允许其它槽作答，重试前重新申请许可。
                        wait_s = backoff[min(retried - 1, len(backoff) - 1)] * (0.8 + 0.4 * random.random())
                        prov_code = prov_code_of(ptext)
                        log(f"  ! [{arm_name} r{rep}] {tid:40s} 供应商不可用（{prov_code or '?'}），{wait_s:.0f}s 后第 {retried}/{max_retry} 次重试")
                        b0 = time.monotonic()
                        t_sleep(wait_s, stop)
                        backoff_s += time.monotonic() - b0
                        if stop is not None and stop.is_set():
                            status = "interrupted"
                            break
                        if isolation.is_link_like(sdir) or isolation.is_link_like(os.path.dirname(wdir)):
                            raise OSError("重试时运行目录异常")
                        isolation.safe_remove_tree(wdir)
                        if os.path.lexists(wdir):
                            raise OSError("重试时无法清空工作目录")
                        for name in ("s", "t"):
                            state = os.path.join(sdir, name)
                            isolation.safe_remove_tree(state)
                            os.mkdir(state)  # 残留旧会话或存储时停止，禁止带入下一次作答。
                        kit = stage_workspace(t, tdir, wdir, docker, cfg) or kit
                        if followup:
                            paired_answer = paired_info = None
                            for path in (ev_path, err_path):
                                if os.path.exists(path + ".revision"):
                                    os.remove(path + ".revision")
                        for _p in (ev_path, err_path):
                            try: open(_p, "w").close()
                            except OSError: pass
                if not dry_run and not leaks:
                    tag(proxy_port, None)
                isolation.unlink_node_modules(wdir)  # 先摘掉预装库的链接，判分器自己会挂
                kit_problems = isolation.check_agent_nodekit(kit["src"], kit["dir"], kit["fp"], kit["src_fp"]) if kit else []
                if kit_problems:
                    log(f"  ! [{arm_name} r{rep}] {tid:40s} JS 工具包被改动：{'；'.join(kit_problems)}（记 nodekit_tampered，副本已作废重建）")
                # 没真正跑过的（启动前被拦 / dry-run / 供应商不可用）不判分：否则会以“空答卷判错”的名义混进正确率
                graded = (status in ("ok", "timeout") or str(status).startswith("exit")) and status not in ("provider_error", "interrupted")
                grade_dir = wdir
                if followup and graded:
                    # Seal the two deliverables outside the candidate tree, also for deferred grading.
                    grade_dir = os.path.join(ldir, "work")
                    handoff.write_answer(grade_dir, paired_answer)
                if deferred:  # 这里不评分；答案在整个作答阶段都不会被解出来
                    g = {"pass": None, "frac": None, "detail": {"pending": True} if graded else {"skipped": status}}
                elif not graded:
                    g = {"pass": False, "frac": 0.0, "detail": {"skipped": status}}
                else:
                    # 作答已结束。评分器异常必须保留原 rid 和答卷，不能记成可自动重抽的 crash。
                    try:
                        g = grade.grade(tdir, grade_dir, grader_cmd=cfg.get("external_grader_cmd"),
                                        grader_version=cfg.get("external_grader_version"))
                    except Exception as ex:
                        g = {"pass": None, "frac": None, "detail": {"grader_error": repr(ex)[:300]}}
                    if "grader_error" in g["detail"]:
                        g = {**g, "pass": None, "frac": None}
                        log(f"  ! [{arm_name} r{rep}] {tid} 判分器报错，保留答卷供 grade 补评：{g['detail']['grader_error']}")
                # 审计 RT-02：会话/存储归档走安全归档器（不跟随链接、不跨盘复制链接目标、文件数/字节上限）。
                archive_issues = []
                for sub_, dst_name in (("s", "session"), ("t", "storage")):
                    src_sub = os.path.join(sdir, sub_)
                    if os.path.lexists(src_sub):
                        dst_sub = os.path.join(ldir, dst_name)
                        if os.path.lexists(dst_sub):
                            isolation.safe_remove_tree(dst_sub)
                        archive_issues += [f"{dst_name}: {p}" for p in isolation.safe_archive_tree(src_sub, dst_sub)]
                ev = events_summary(ev_path, os.path.join(ldir, "session"))
                isolation.safe_remove_tree(sdir)
                kw = cfg.get("keep_workdirs", "move")
                kw = {True: "move", False: "keep", None: "move"}.get(kw, kw) if not isinstance(kw, str) else kw  # true 曾被当成“留在原地”
                if deferred or "grader_error" in g["detail"]:  # 待评、补评的答卷不能删，也不能留在原地
                    kw = "move"
                if kw == "move":  # 跑完把工作目录挪到 runner 侧，免得被后面的运行在隔壁目录看到
                    dst_work = os.path.join(ldir, "artifacts" if followup else "work")
                    if os.path.lexists(dst_work):
                        isolation.safe_remove_tree(dst_work)
                    archive_issues += [f"work: {p}" for p in isolation.safe_archive_tree(wdir, dst_work)]
                    isolation.safe_remove_tree(wdir)
                elif kw == "delete":
                    isolation.safe_remove_tree(wdir)
                    if followup and graded:
                        isolation.safe_remove_tree(grade_dir)
                if kw in ("move", "delete"):
                    try:
                        os.rmdir(os.path.dirname(wdir))  # 顺手清理空的 <tmp>/w/<rid>/ 父目录
                    except OSError:
                        pass
                # 事后筛查：碰到别的运行的工作目录/状态目录（随机 ID 不是自己）也算疑似偷看
                sib = re.compile("(?:%s)[\\\\/](?!%s)[0-9a-f]{12}" % ("|".join(re.escape(x) for x in {wroot, wroot.replace("\\", "/"), sroot, sroot.replace("\\", "/")}), rid), re.I)
                scan_paths = [ev_path, err_path]
                scan_problems = []
                sess_root = os.path.join(ldir, "session")
                if os.path.lexists(sess_root):
                    if isolation.is_link_like(sess_root):
                        scan_problems.append("session 目录是符号链接/目录联接")
                    else:
                        def _scan_issue(kind, rel, detail, _probs=scan_problems):
                            _probs.append(f"{kind}:{rel}")
                        for d_, _dirs, files_ in leakcheck.safe_walk(sess_root, on_issue=_scan_issue):
                            for f_ in files_:
                                scan_paths.append(os.path.join(d_, f_))
                suspect = post_scan(scan_paths, rid, (LEAK, sib, PARENT_RX), known_rids(out_dir))
                if archive_issues and not suspect:
                    suspect = "归档时跳过不安全条目：" + "; ".join(archive_issues[:3])
                if scan_problems and not suspect:
                    suspect = "会话归档含不安全条目：" + "; ".join(scan_problems[:3])
                rec = {"model": experiment["model"], "experiment": experiment, "cluster": t.get("cluster"), "arm": arm_name, "task_id": tid, "task_sha": want_sha[tid], "rep": rep, "rid": rid, "dimension": t["dimension"], "source": t["source"],
                       "stratum": t.get("stratum"), "role": t.get("role"), "status": status, "wall_s": round(wall, 1),
                       "graded": graded, "pass": g["pass"], "frac": g["frac"], "detail": g["detail"], "grading_id": g.get("grading_id"), "tag": rid, "ts": t0, "isolation": mode, "host": isolation.host_platform(cfg),
                       "events": ev, "leak_suspect": bool(suspect or kit_problems),
                       "retried": retried, "provider_status": prov_code, "provider_msg": prov_msg,
                       "queue_s": round(queue_s, 1), "backoff_s": round(backoff_s, 1), "attempts_wall_s": attempts_wall,
                       "attempt_windows": attempt_windows, "resampled": resampled.get((tid, rep), 0),
                       **execution,
                       "unverified": unverified, "plan": cfg.get("_plan")}
                if paired_info:
                    rec["handoff"] = paired_info
                if not deferred:
                    rec = outcomes.normalize(rec)
                if suspect:
                    rec["leak_evidence"] = suspect
                if archive_issues:
                    rec["archive_issues"] = archive_issues[:20]
                if kit_problems:
                    rec["nodekit_tampered"] = kit_problems
                integrity.append_jsonl(res_path, rec)
                saved = True
                gate_note(status != "provider_error")  # 供应商错误率过高时熔断器会降并发
                n += 1
                mark = ("·" if graded else "✘") if deferred else ("·" if outcomes.structural(rec) else ("✔" if rec["pass"] else "✘"))  # · = 已作答，待评分
                log(f"[{arm_name} r{rep}] {tid:40s} {mark} {wall:6.0f}s {status}")
            except Exception as ex:
                # 一旦有可能产生费用，不能把收尾故障记成普通 crash 后自动重抽。
                if halt is not None:
                    halt.set()
                if saved:
                    raise  # 例如输出流关闭。账本已落盘，不追加第二种终态。
                if wdir and os.path.isdir(wdir) and not isolation.is_link_like(wdir):
                    try:
                        isolation.unlink_node_modules(wdir)
                        if ldir:
                            os.makedirs(ldir, exist_ok=True)
                            target = os.path.join(ldir, "artifacts" if followup else "work")
                            if not os.path.exists(target):
                                isolation.safe_archive_tree(wdir, target)
                                isolation.safe_remove_tree(wdir)
                    except OSError:
                        pass  # 移动失败必须留下原件，包括跨盘移动只复制了一部分的情形。
                    if os.path.isdir(wdir) and not isolation.is_link_like(wdir):
                        log(f"  ! 归档不完整，请保留原工作目录：{wdir}")
                if not dry_run:
                    tag(proxy_port, None)
                if sdir and not submitted:
                    isolation.safe_remove_tree(sdir)
                rid = rid or isolation.new_id()
                failure = "archive_error" if submitted else "crash"
                rec = {"model": experiment["model"], "experiment": experiment, "cluster": t.get("cluster"), "arm": arm_name, "task_id": tid, "task_sha": want_sha.get(tid), "rep": rep, "rid": rid, "dimension": t.get("dimension"),
                       "source": t.get("source"), "stratum": t.get("stratum"), "role": t.get("role"),
                       "status": failure, "submitted": submitted, "wall_s": None, "graded": False, "pass": False, "frac": 0.0,
                       "detail": {"error": repr(ex)[:300], "traceback": traceback.format_exc()[-1500:],
                                  "original_status": status},
                       "tag": rid, "ts": time.time(), "isolation": mode, "host": isolation.host_platform(cfg), "events": {}, "leak_suspect": False,
                       "retried": retried, "provider_status": None, "provider_msg": "",
                       **execution, "unverified": unverified, "plan": cfg.get("_plan"), "resampled": resampled.get((tid, rep), 0)}
                log(f"[{arm_name} r{rep}] {tid:40s} ✘ {failure} rid={rid} {type(ex).__name__}: {str(ex)[:120]}；停止新作答")
                integrity.append_jsonl(res_path, rec)
                return n + 1
            finally:
                gate_done()  # 无论这道题成功、失败还是崩了，都要把并发许可还回去
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True); ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--tasks", default=os.path.join(ROOT, "tasks"))
    ap.add_argument("--split", default="main", choices=["main", "reserve", "pool", "all"])
    ap.add_argument("--reps", type=int, nargs="+", default=[0], help="要跑的重复号，例如 --reps 0 1 2")
    ap.add_argument("--out", default=os.path.join(ROOT, "runs")); ap.add_argument("--only", nargs="+")
    ap.add_argument("--proxy-port", type=int, required=True)
    ap.add_argument("--dry-run", action="store_true", help="不调 DSH，只检查流程")
    ap.add_argument("--unverified", action="store_true", help="显式允许 Docker 使用可写的当前 profile 做诊断")
    a = ap.parse_args()
    cfg = load_cfg(a.config)
    if cfg.get("isolation") == "docker" and isolation.home_mount_mode(cfg) == "rw" and not a.unverified:
        ap.error("docker_home_mount=rw 需要显式确认 --unverified")
    if any(r < 0 for r in a.reps) or len(set(a.reps)) != len(a.reps):
        ap.error("--reps 必须是互不重复的非负整数")
    with integrity.maintenance_lock(a.out):
        integrity.require_intact(a.out)
        halt = threading.Event()
        run_slot(dict(cfg, _unverified=True, _halt_new=halt), a.arm, a.reps, a.split, a.tasks, a.out,
                 a.proxy_port, a.only, a.dry_run)
        return int(halt.is_set())


if __name__ == "__main__":
    sys.exit(main())
