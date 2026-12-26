#!/usr/bin/env python3
"""全流程演练（不开真模型）：搭一个临时的“演练根目录”，用模拟 dsh + 模拟 Anthropic 接口，
把 doctor → setup → smoke → pre → calibrate → stage1 → interim → stage2 → report 全跑一遍，
再按清单逐条核对产物（记账、判分、选题、非劣效、评分卡、健康度表）。

为什么要有它：真跑一次要几十小时和真金白银，而绝大多数“流程坏掉”都是接线问题（覆盖层没生效、
代理没记到、判分崩了、选题把题全剔光、报告里区间是 NaN）。这些问题在一分钟内就能演练出来。

用法：python bench/mock/rehearse.py [--keep] [--tasks 44] [--three-arm]
  --tasks 44（默认）用大样本配额，校准后应跨过正式 30 题/10 簇门槛，断言同解臂「是」、空答卷臂「未能证明」；
  --tasks 10/14 保留为低于门槛的小样本场景，断言候选臂必须是「样本不足，不下结论」而不是「是」。
"""
import argparse, glob, json, os, re, shutil, socket, subprocess, sys, tempfile, threading, time
from contextlib import ExitStack, contextmanager

if __package__:
    from . import fake_api
else:
    import fake_api

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(os.path.dirname(HERE))          # 包根目录
PY = sys.executable

# 演练用的题目：覆盖各类判分器；ssb 那一道故意留着——本机缺 openpyxl 时它必然被判分器报错，
# 正好用来验证 calibrate 的“坏题剔除 + 候补补位”路径。
WANT = [
    ("mcq", 3), ("exact_int", 3), ("self_chain", 3), ("self_o", 4),
    ("ssb_cells", 1),   # 故意留着：本机缺 openpyxl 时它必然报错，用来验证“坏题剔除”
]

# --tasks <= 14 保留旧配额：校准后只有 7~9 题、5~10 簇，故意低于正式门槛，用来验证小样本不给「是」。
# --tasks >= 30 用大样本配额（按判分器类别分配、优先 main），让演练真正跨过 30 题/10 簇门槛。
SMALL_TASKS = 14
DEFAULT_TASKS = 44


def _grader_kind(grader):
    return "self_o" if str(grader).startswith("self_o_") else str(grader)


def pick_tasks(pkg, limit):
    rows = []
    for tid in sorted(os.listdir(os.path.join(pkg, "tasks"))):
        p = os.path.join(pkg, "tasks", tid, "task.json")
        if os.path.isfile(p):
            rows.append((tid, json.load(open(p, encoding="utf-8"))))
    out, used = [], set()
    if limit <= SMALL_TASKS:
        for kind, n in WANT:
            got = 0
            for tid, t in rows:
                if got >= n or tid in used:
                    continue
                if _grader_kind(t["grader"]) == kind:
                    out.append(tid); used.add(tid); got += 1
        # 补两个同组候补，让 calibrate 有东西可以补位
        for tid, t in rows:
            if len(out) >= limit:
                break
            if tid not in used and t.get("role") == "reserve":
                out.append(tid); used.add(tid)
        return out[:limit]
    quotas = {"mcq": round(limit * 0.40), "exact_int": round(limit * 0.15),
              "self_chain": round(limit * 0.10), "self_o": round(limit * 0.25)}
    quotas["ssb_cells"] = max(0, limit - sum(quotas.values()))
    for kind in ("mcq", "exact_int", "self_chain", "self_o", "ssb_cells"):
        cand = [(tid, t) for tid, t in rows if _grader_kind(t["grader"]) == kind]
        cand.sort(key=lambda x: (x[1].get("role") != "main", x[0]))
        for tid, _ in cand[:quotas.get(kind, 0)]:
            if tid not in used:
                out.append(tid); used.add(tid)
    for tid, t in sorted(rows, key=lambda x: (x[1].get("role") != "main", x[0])):
        if len(out) >= limit:
            break
        if tid not in used:
            out.append(tid); used.add(tid)
    return out[:limit]


@contextmanager
def mock_api(*, with_server=False):
    """由操作系统选端口，监听成功才返回，退出（含异常）时关闭本次演练的服务。"""
    with fake_api.serve(0) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield server if with_server else server.server_port
        finally:
            server.shutdown()
            thread.join()


def _proxy_ports(arms, api_port):
    # 同时占住所有候选端口，防止同一配置拿到重复值。交给子进程前必须释放；
    # doctor 仍照常检查，运行槽仍可避让之后发生的占用。
    with ExitStack() as stack:
        for arm in arms:
            while True:
                sock = stack.enter_context(socket.socket())
                if os.name == "nt":
                    sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_EXCLUSIVEADDRUSE", -5), 1)
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
                if port != api_port:
                    arm["proxy_port"] = port
                    break


def build(pkg, root, tids, side, three_arm=False, api_port=8799):
    """root = 演练用的测试包副本；side = 包外的运行目录（模拟 dsh、DSH_HOME、工作目录、状态目录）。

    运行路径放在包外，与真实部署的要求一致（审计 R-17：放在包目录下面会被事后筛查当成碰到 runner 侧，
    doctor 会标 ✘）；这样演练也能断言 doctor 全绿，而不是对一屏预期中的 ✘ 视而不见。"""
    for d in ("bench", "prompts", "overlays", "manifest", "docker", "suites"):
        src = os.path.join(pkg, d)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(root, d))
    shutil.copy2(os.path.join(pkg, "config.example.json"), os.path.join(root, "config.example.json"))
    if os.path.exists(os.path.join(pkg, "VERSION")):
        shutil.copy2(os.path.join(pkg, "VERSION"), os.path.join(root, "VERSION"))
    os.makedirs(os.path.join(root, "tasks"))
    for tid in tids:
        shutil.copytree(os.path.join(pkg, "tasks", tid), os.path.join(root, "tasks", tid))
    shutil.copy2(os.path.join(pkg, "tasks", "_answers.bin"), os.path.join(root, "tasks", "_answers.bin"))
    mk = os.path.join(side, "mk"); os.makedirs(mk)
    for f in ("fake_dsh.py", "fake_api.py"):
        shutil.copy2(os.path.join(pkg, "bench", "mock", f), os.path.join(mk, f))
    with open(os.path.join(mk, "repo.txt"), "w", encoding="utf-8") as f:
        f.write(root)  # 模拟 dsh 从这里找题目包（不进启动命令行）
    cfg = json.load(open(os.path.join(pkg, "config.example.json"), encoding="utf-8"))
    cfg["dsh_command"] = [PY, os.path.join(mk, "fake_dsh.py"), "--mode", "mixed"]
    cfg["upstream"] = f"http://127.0.0.1:{api_port}"
    cfg["proxy_base_port"] = min(api_port, 65000)  # 增槽按 base + 50 + i 取端口，留出向上避让余量
    cfg["dsh_version_pin"] = ""
    cfg["dsh_home"] = os.path.join(side, "home")
    cfg["work_root"] = os.path.join(side, "w")
    cfg["state_root"] = os.path.join(side, "st")
    cfg["smoke_tasks"] = [t for t in tids if "mmlu" in t][:1] + [t for t in tids if "needle" in t][:1]
    if three_arm:
        patch = "overlays/mock-empty.patch.yml"
        with open(os.path.join(root, patch), "w", encoding="utf-8") as f:
            f.write("- id: local-response\n  config:\n    mockResponse: empty\n")
        cfg["arms"]["empty"] = dict(cfg["arms"]["std"],
                                    patches=cfg["arms"]["std"]["patches"] + [patch])
        for stage in cfg["stages"].values():
            stage["arms"].append("empty")
    _proxy_ports(cfg["arms"].values(), api_port)
    cfg["final_stage"] = "stage2"
    cfg["stages"]["stage1"]["rep_to"] = 2
    cfg["stages"]["stage2"]["rep_from"] = 2
    cfg["stages"]["stage2"]["rep_to"] = 4
    cfg["stages"]["stage2"]["slots_per_arm"] = 2
    cfg["provider_health_probes"] = 1
    cfg["model_version_expected"] = "DeepSeek-V4.1-Flash-1017"
    cfg["slot_shards"] = 1
    # mock dsh 提供不了 agent preset（它只合成几行配置），保真检查无法端到端跑；
    # 改成直接调用 compare() 验语义（见 setup 的「保真门禁」一条），所以这里把 preset 留空。
    for _arm in cfg["arms"].values():
        _arm["preset"] = None
    cfg["pre_repeats"] = 2
    json.dump(cfg, open(os.path.join(root, "config.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return cfg


def mock_env(root):
    # setup 会从 DSH_HOME 复制凭据。模拟服务只需要占位值，不能使用操作者的账号。
    env = dict(os.environ, DSH_HOME=os.path.join(root, "_empty_home"), DEEPSEEK_API_KEY="offline-mock",
               DSHBENCH_SKIP_JS_CACHE="1", PYTHONUTF8="1", DSHB_MIN_PAIRS="3")
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "WB_PROXY_API_KEY"):
        env.pop(key, None)
    return env


def run(root, step, extra=(), timeout=3600):
    cmd = [PY, os.path.join(root, "bench", "bench.py"), step, *extra]
    env = mock_env(root)
    t0 = time.time()
    p = subprocess.run(cmd, cwd=root, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout, env=env)
    dt = time.time() - t0
    print(f"\n$ bench.py {step}  ({dt:.1f}s, rc={p.returncode})")
    tail = (p.stdout or "").strip().splitlines()
    print("\n".join("   " + l for l in tail[-14:]))
    if p.returncode != 0:
        print("   --- stderr ---\n" + "\n".join("   " + l for l in (p.stderr or "").strip().splitlines()[-12:]))
    return p


def check(name, ok, detail=""):
    print(f"  {'✔' if ok else '✘'} {name}" + (f"  {detail}" if detail else ""))
    return bool(ok)


def jl(path):
    out = []
    if os.path.exists(path):
        for l in open(path, encoding="utf-8"):
            l = l.strip()
            if l:
                out.append(json.loads(l))
    return out


def gate_verdict_errors(data):
    """核对非劣效判定是否守住最小样本门槛（审计 S-F3；演练与回归测试共用，返回问题列表）。

    低于门槛（配对题 < min_items 或独立簇 < min_clusters）的候选臂不得判「是」；
    未放宽门槛、非期中且设计一致的报告里，低于门槛必须明确标成「样本不足」。"""
    meta = data.get("meta") or {}
    try:
        min_items, min_clusters = int(meta.get("min_items") or 0), int(meta.get("min_clusters") or 0)
    except (TypeError, ValueError):
        return [f"meta 里的样本门槛无效：{meta.get('min_items')!r}/{meta.get('min_clusters')!r}"]
    rows = data.get("paired")
    if not isinstance(rows, list) or not rows:
        return ["报告没有 paired 配对行，无法核对非劣效判定"]
    problems = []
    for row in rows:
        arm, ni = row.get("arm"), row.get("non_inferior")
        n_items, n_clusters = int(row.get("n_items") or 0), int(row.get("n_clusters") or 0)
        below = n_items < min_items or n_clusters < min_clusters
        if below and ni == "是":
            problems.append(f"{arm} 仅 {n_items} 题/{n_clusters} 簇（门槛 {min_items}/{min_clusters}）却被判「是」")
        elif below and "样本不足" not in str(ni) and not row.get("design_issues") and not meta.get("interim"):
            problems.append(f"{arm} 低于门槛却未标「样本不足」：{ni!r}")
    return problems


def _close(a, b, tol=1e-9):
    """递归比较快照重算与 live 结果里的数值（浮点给相对/绝对容差）。"""
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_close(a[k], b[k], tol) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(_close(x, y, tol) for x, y in zip(a, b))
    if isinstance(a, bool) or isinstance(b, bool):
        return a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    return a == b


def verdict_mismatches(data):
    """按样本门槛推导每个候选臂应有的 non_inferior 实际值，返回 (是否跨过门槛, 不一致列表)。

    低于门槛 → 「样本不足，不下结论」；跨过门槛 → 同解臂（非 empty）「是」、空答卷负对照「未能证明」。"""
    meta = data.get("meta") or {}
    rows = data.get("paired") or []
    min_items, min_clusters = int(meta.get("min_items") or 0), int(meta.get("min_clusters") or 0)
    gate_met = bool(rows) and all((r.get("n_items") or 0) >= min_items and (r.get("n_clusters") or 0) >= min_clusters
                                  for r in rows)
    bad = []
    for row in rows:
        arm = row.get("arm")
        want = ("未能证明" if arm == "empty" else "是") if gate_met else "样本不足，不下结论"
        if row.get("non_inferior") != want:
            bad.append(f"{arm}: {row.get('non_inferior')!r} != {want!r}")
    return gate_met, bad


def prepare_root(arg_root):
    """准备演练根目录：绝不递归删除已有目录或已有文件。

    - 未指定 `--root`：新建临时目录；
    - 指定了不存在的路径：创建该目录；
    - 指定了已存在的空目录：直接使用（退出清理时也不删除该父目录本身）；
    - 指定了已存在的非空目录或文件：直接拒绝报错，防止误删用户数据。
    返回 `(root_path, owned_root)`。
    """
    if not arg_root:
        return tempfile.mkdtemp(prefix="rhrs_"), True
    root = os.path.abspath(arg_root)
    if os.path.exists(root):
        if not os.path.isdir(root):
            raise SystemExit(f"✘ --root 目标不是目录：{root}")
        if os.listdir(root):
            raise SystemExit(f"✘ 拒绝使用非空目录作为 --root：{root}（请指定不存在的新目录或空目录，避免误删已有文件）")
        return root, False
    os.makedirs(root)
    return root, True


@contextmanager
def rehearsal_dirs(arg_root, keep):
    root, owned_root = prepare_root(arg_root)
    with ExitStack() as cleanup:
        if not keep and owned_root:
            cleanup.callback(shutil.rmtree, root, ignore_errors=True)
        side = tempfile.mkdtemp(prefix="rhenv_")
        if not keep:
            cleanup.callback(shutil.rmtree, side, ignore_errors=True)
        else:
            print(f"（--keep：演练目录保留在 {root}，运行目录 {side}）")
        yield root, side
        # 调用方提供的空目录只在正常完成后清理内容，异常时不递归删除调用方的文件。
        if not keep and not owned_root:
            for entry in os.listdir(root):
                p = os.path.join(root, entry)
                if os.path.isdir(p) and not os.path.islink(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass


def exact_grid(rows, arms, tids, repeats):
    expected = {(a, tid, rep) for a in arms for tid in tids for rep in range(repeats)}
    actual = {(r["arm"], r["task_id"], r["rep"]) for r in rows}
    return (bool(expected) and len(rows) == len(expected) and expected == actual
            and all(r.get("status") == "ok" and r.get("graded") is True
                    and isinstance(r.get("pass"), bool) and not r.get("leak_suspect")
                    and "grader_error" not in (r.get("detail") or {}) for r in rows))


def check_stage(label, rc, rows, arms, tids, repeats):
    """中断或缺卷时停在出错阶段，避免用不完整的配对数据验算统计报告。"""
    ok = rc == 0 and exact_grid(rows, arms, tids, repeats)
    info = f"{len(rows)}/{len(arms) * len(tids) * repeats}"
    if not ok:
        present = {(r["arm"], r["task_id"], r["rep"]) for r in rows}
        missing = [f"{a}/{t}/r{i}" for a in arms for t in sorted(tids) for i in range(repeats)
                   if (a, t, i) not in present]
        info += f"，退出码 {rc}，缺 {len(missing)} 份"
        if missing:
            info += "，例如 " + "、".join(missing[:3])
        info += "。停止演练，不计算后续统计。"
    return check(label, ok, info)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--keep", action="store_true")
    ap.add_argument("--tasks", type=int, default=DEFAULT_TASKS); ap.add_argument("--root", default=None)
    ap.add_argument("--three-arm", action="store_true", help="增加等费用、空答卷的负对照臂")
    a = ap.parse_args()
    if a.tasks < 1:
        ap.error("--tasks 必须为正整数")
    tids = pick_tasks(PKG, a.tasks)
    results = []
    with rehearsal_dirs(a.root, a.keep) as (root, side), mock_api(with_server=True) as api:
        print(f"演练根目录 {root}（运行目录 {side}）\n题目 {len(tids)} 道：" + ", ".join(tids))
        cfg0 = build(PKG, root, tids, side, three_arm=a.three_arm, api_port=api.server_port)
        p = run(root, "doctor")
        _doc = p.stdout or ""
        # 运行路径都在包外：doctor 不该有任何 ✘（唯一预期的提示是 GPQA 未下载，那是 !）
        results.append(check("doctor: 运行路径在包外，体检无 ✘、返回码 0",
                             p.returncode == 0 and "✘" not in _doc and "体检通过" in _doc,
                             f"rc={p.returncode} ✘×{_doc.count('✘')}"))
        # 保真放行表按 DSH 版本选节、对不上就 fail-closed（审计 R-20）。模拟 dsh 报 0.2.1-rc.5：
        # 真实放行表里没有这个版本的节 → 必须拒绝判定；只有在演练自己的副本里注入 mock 专用节才放行。
        # 仓库里的 bench/fidelity_allow.yml 不为 mock 开口子。
        original_path = sys.path[:]
        try:
            sys.path.insert(0, os.path.join(root, "bench"))
            import preset_fidelity as _pf
        finally:
            sys.path[:] = original_path
        child_env = mock_env(root)
        _mock_ver = subprocess.run(cfg0["dsh_command"] + ["--version"], capture_output=True,
                                   encoding="utf-8", env=child_env, check=True, timeout=60).stdout.strip()
        try:
            _pf.load_policy(os.path.join(root, "bench", "fidelity_allow.yml"), _mock_ver)
            _closed = False
        except _pf.PolicyError:
            _closed = True
        results.append(check(f"setup: 真实放行表对未登记的 DSH 版本 fail-closed（{_mock_ver}）", _closed))
        _mock_allow = os.path.join(side, "fidelity_allow.mock.yml")
        _doc_allow = __import__("yaml").safe_load(open(os.path.join(root, "bench", "fidelity_allow.yml"), encoding="utf-8"))
        _doc_allow["sections"].append({"id": "mock-dsh", "versions": [_pf.version_of(_mock_ver)], "web_only": ["time-context"],
                                       "allow": {}, "absent_allow": {}})
        with open(_mock_allow, "w", encoding="utf-8") as f:
            __import__("yaml").safe_dump(_doc_allow, f, allow_unicode=True)
        try:
            _sel = _pf.load_policy(_mock_allow, _mock_ver)["id"]
        except _pf.PolicyError as ex:
            _sel = f"PolicyError: {ex}"
        results.append(check("setup: 注入 mock 专用节后按版本选中该节（只在演练副本里）", _sel == "mock-dsh", str(_sel)))
        p = run(root, "setup")
        info = json.load(open(os.path.join(root, "runs", "_setup", "setup.json"), encoding="utf-8"))
        cfg = json.load(open(os.path.join(root, "config.json"), encoding="utf-8"))
        arm_names = sorted(cfg["arms"])
        # 保真检查单列：mock 的合成 dump 只有几行，真实预设必然对不上 —— 这里要验的是「门禁会拦」，
        # 不是「门禁放行」，所以把保真条目从「金丝雀全绿」里摘出来单独判（见下面两条 check）。
        def _is_fid(msg):
            return str(msg).startswith("保真检查")
        checks = {arm: [ok for ok, m in values if not _is_fid(m)] for arm, values in info.get("arms", {}).items()}
        canary_ok = set(checks) == set(arm_names) and all(v and all(v) for v in checks.values())
        results.append(check(f"setup: {len(arm_names)} 个臂金丝雀全绿", p.returncode == 0 and canary_ok,
                             json.dumps({k: [ok for ok, _ in v] for k, v in info.get("arms", {}).items()})))
        # 覆盖层是不是真的进了合成配置：不再点名某个臂（原来写死内部 v3 臂与它的规则串，公开版没有那个臂），
        # 改成「每个臂都有 dump、且各臂 dump 互不相同」—— 这正是历史上「覆盖层被静默忽略、两臂其实一样」的样子。
        dumps = {}
        for arm in arm_names:
            fp = os.path.join(root, "runs", "_setup", f"{arm}.dump.txt")
            dumps[arm] = open(fp, encoding="utf-8").read() if os.path.exists(fp) else ""
        results.append(check("setup: 每个臂都生成了合成配置 dump", all(dumps.values()), ",".join(sorted(k for k, v in dumps.items() if not v)) or "全部有"))
        # 保真门禁的语义单测（P0-1 回归）：预设要求的行在合成配置里缺失必须判 mismatch，
        # 只有 WEB_ONLY 里的行才允许算「headless 口径缺失」。
        _pro = {"tool-workflow": {"id": "tool-workflow", "disabled": True}, "time-context": {"id": "time-context"}}
        _bk = _pf.compare(_pro, "tool-presentation" + chr(10) + "  ptc: true" + chr(10), {})
        _mis = [x[0] for x in _bk["mismatch"]]
        _abs = [x[0] for x in _bk["absent-in-headless"]]
        results.append(check("setup: 保真门禁（缺行判 mismatch、web 专用行才算 absent）",
                               "tool-workflow" in _mis and "time-context" in _abs,
                               "mismatch=%s absent=%s" % (_mis, _abs)))
        _empty = os.path.join(root, "runs", "_setup", "invalid-empty.dump.txt")
        open(_empty, "w").close()
        _r3 = subprocess.run([PY, os.path.join(root, "bench", "preset_fidelity.py"), "--arm", arm_names[0],
                                  "--preset", "standard", "--preset-file", os.devnull, "--dump", _empty],
                                 capture_output=True, encoding="utf-8", env=child_env, timeout=120)
        results.append(check("setup: 空 dump 被拒绝（rc=2，不是「全部一致」）",
                               _r3.returncode == 2 and "dump 只有 0 行" in _r3.stdout and "拒绝判定保真" in _r3.stdout,
                               "rc=%d %s" % (_r3.returncode, (_r3.stdout or "").strip()[-110:])))
        # profile、路径、端口不同不代表覆盖层真的不同，比较时剔除这些噪声。
        def treatment(dump):
            rows = [s for s in dump.splitlines() if s.startswith((" ", "-"))]
            return re.sub(r"127[.]0[.]0[.]1:\d+|(?:[A-Za-z]:)?[^\s]+[/\\](s|t)\b", "<runtime>", "\n".join(rows))
        uniq = len({treatment(v) for v in dumps.values()})
        results.append(check("setup: 各臂的合成配置互不相同（覆盖层没被忽略）", uniq == len(dumps),
                             f"{uniq} 种 / {len(dumps)} 臂"))

        plan = run(root, "smoke", ["--plan"])
        capped = run(root, "smoke", ["--max-new", "0"])
        results.append(check("预览和超限: 模拟上游收到 0 个请求（含探测）",
                             plan.returncode == 0 and capped.returncode == 2 and "--max-new" in capped.stdout
                             and api.post_count == 0 and not glob.glob(os.path.join(root, "runs_smoke", "*.jsonl"))))
        p = run(root, "smoke", ["--max-new", str(len(arm_names) * len(cfg["smoke_tasks"]))])
        sm = [r for f in glob.glob(os.path.join(root, "runs_smoke", "results_*.jsonl")) for r in jl(f)]
        n_smoke = len(json.load(open(os.path.join(root, "config.json"), encoding="utf-8"))["smoke_tasks"])
        results.append(check("smoke: 返回码为 0（含工具面实测通过）", p.returncode == 0, f"rc={p.returncode}"))
        results.append(check("smoke: 每臂把每道冒烟题都跑了", len(sm) == len(arm_names) * n_smoke, str(len(sm)) + "/" + str(len(arm_names) * n_smoke)))
        us = [u for f in glob.glob(os.path.join(root, "runs_smoke", "usage_*.jsonl")) for u in jl(f)]
        results.append(check("smoke: 代理记到了请求", len(us) > 0, f"{len(us)} 条"))
        results.append(check("smoke: 服务端模型名是 V4.1-Flash-1017", any(u.get("resp_model") == "DeepSeek-V4.1-Flash-1017" for u in us)))
        results.append(check("smoke: token 三类都非零", any(u.get("cache_read_input_tokens", 0) > 0 and u.get("input_tokens", 0) > 0 and u.get("output_tokens", 0) > 0 for u in us)))

        results.append(check("pre: 命令成功", run(root, "pre").returncode == 0))
        p = run(root, "calibrate")
        fin = json.load(open(os.path.join(root, "manifest", "final_ids.json"), encoding="utf-8")) \
            if os.path.exists(os.path.join(root, "manifest", "final_ids.json")) else {}
        got = fin.get("final") or fin.get("ids") or []
        n_keep = len(got)
        results.append(check("calibrate: 选出了正式题单", p.returncode == 0 and n_keep > 0, str(n_keep) + " 题"))
        pre = [json.loads(l) for f in glob.glob(os.path.join(root, "runs_pre", "results_std_r*.jsonl")) for l in open(f, encoding="utf-8")]
        by_task = {}
        for r in pre:
            by_task.setdefault(r["task_id"], []).append(r)
        kept_ids = [g["task_id"] if isinstance(g, dict) else g for g in got]
        solved_main = [t for t, rs in by_task.items() if rs[0].get("role") == "main" and all(r["pass"] for r in rs)]
        results.append(check("calibrate: 标准臂两次都做对的正式题一个都没误删",
                             not [t for t in solved_main if t not in kept_ids],
                             str(len(solved_main)) + " 道全对的正式题，入选 " + str(len([t for t in solved_main if t in kept_ids]))))
        ssb = [t for t in tids if "ssb" in t]
        try:
            __import__("openpyxl")
            has_openpyxl = True
        except ImportError:
            has_openpyxl = False
        if ssb and not has_openpyxl:
            results.append(check("calibrate: 判分器报错的题被剔除（无 openpyxl 的表格题）",
                                 all(t not in kept_ids for t in ssb)))
        elif ssb:
            results.append(check("calibrate: 有 openpyxl 时表格题未因缺库报错",
                                 not any("grader_error" in (r.get("detail") or {}) for r in pre if r["task_id"] in ssb)))

        before = api.post_count
        plan = run(root, "stage1", ["--plan"])
        results.append(check("stage1: 计划预览不请求上游", plan.returncode == 0 and api.post_count == before))
        p = run(root, "stage1", ["--max-new", str(len(kept_ids) * 2 * len(arm_names))])
        res = [r for f in glob.glob(os.path.join(root, "runs", "results_*.jsonl")) for r in jl(f)]
        arms = sorted({r["arm"] for r in res})
        results.append(check_stage("stage1: 臂×题×遍完整且不重复", p.returncode, res, arm_names, kept_ids, 2))
        if not results[-1]:
            return 1
        results.append(check("stage1: 没有 crash 记录", not [r for r in res if r.get("status") == "crash"]))
        results.append(check("stage1: 每个臂都有结果", len(arms) == len(arm_names), ",".join(arms)))
        results.append(check("stage1: 每次运行均已实际判分", all(r.get("graded") is True and isinstance(r.get("pass"), bool) for r in res)))
        results.append(check("stage1: 至少一次判对", any(r["pass"] for r in res)))
        # 校准后可能只剩可解题，因此合并预跑与正式题检查正、负对照。
        both = res + pre
        pooled = sum(r["pass"] for r in both) / max(len(both), 1)
        results.append(check("pre+stage1: 正确率不是退化的 0 或 1（判分器既会给对也会给错）",
                             0 < pooled < 1, "合并正确率 %.2f（%d 次运行）" % (pooled, len(both))))
        # 测试与评分隔离
        att = [r for f in glob.glob(os.path.join(root, "runs", "attempts_*.jsonl")) for r in jl(f)]
        results.append(check("隔离: 作答记录里没有分数（作答阶段没判分）", att and all(r.get("pass") is None for r in att), f"{len(att)} 条作答"))
        results.append(check("隔离: 每条结果都对得上一条作答记录", len(att) == len(res) == len({r["rid"] for r in res}) and {r["rid"] for r in res} == {r["rid"] for r in att}))
        last_run_end = max((r.get("ts") or 0) + (r.get("wall_s") or 0) for r in att)
        results.append(check("隔离: 评分全部发生在最后一题作答结束之后", all((r.get("graded_at") or 0) >= last_run_end for r in res)))
        ua = [u for f in glob.glob(os.path.join(root, "runs", "usage_*.jsonl")) for u in jl(f)]
        tot_cost = sum((u.get("cache_read_input_tokens", 0) * 0.04 + u.get("input_tokens", 0) * 2.0 +
                        u.get("output_tokens", 0) * 8.0) / 1e6 for u in ua)
        results.append(check("stage1: 每条用量都打上了 tag（费用能落到题上）",
                             len(ua) > 0 and all(u.get("tag") for u in ua), str(len(ua)) + " 条"))
        results.append(check("stage1: 费用算出来不是 0", tot_cost > 0, "¥%.4f" % tot_cost))

        before = api.post_count
        resume = run(root, "stage1", ["--max-new", "0"])
        subset = run(root, "stage1", ["--only", kept_ids[0], "--max-new", "0"])
        results.append(check("stage1: 整段续跑和 --only 复核均无新增请求（含探测）",
                             before > 0 and resume.returncode == subset.returncode == 0 and api.post_count == before))
        interim = run(root, "interim")
        it = open(os.path.join(root, "interim.md"), encoding="utf-8").read() if os.path.exists(os.path.join(root, "interim.md")) else ""
        results.append(check("interim: 出 99% 区间表，仅作诊断", interim.returncode == 0 and "Δ正确率" in it
                             and "99%" in it and "期中诊断，不下结论" in it))

        stage2 = run(root, "stage2")
        final = [r for f in glob.glob(os.path.join(root, "runs", "results_*.jsonl")) for r in jl(f)]
        results.append(check_stage("stage2: 两阶段合并精确覆盖四遍", stage2.returncode, final, arm_names, kept_ids, 4))
        if not results[-1]:
            return 1
        p = run(root, "report")
        rep = open(os.path.join(root, "report.md"), encoding="utf-8").read() if os.path.exists(os.path.join(root, "report.md")) else ""
        results.append(check("report: 有配对比较行", p.returncode == 0 and "非劣效" in rep and "Δ正确率" in rep))
        results.append(check("report: 区间不是 NaN", "nan" not in rep.lower()))
        results.append(check("report: 事件级工具耗时与裁切归因表生成", "工具级耗时、裁切返工与真实压缩归因" in rep))
        results.append(check("report: 评分卡文件生成", os.path.exists(os.path.join(root, "scorecard.md"))))
        html_p = os.path.join(root, "report.html")
        html_txt = open(html_p, encoding="utf-8").read() if os.path.exists(html_p) else ""
        results.append(check("report: 零依赖交互式 report.html 生成",
                             bool(html_txt) and 'id="report-data"' in html_txt and '<script src=' not in html_txt,
                             f"{len(html_txt.encode('utf-8'))/1024:.1f} KB" if html_txt else "missing"))
        with open(os.path.join(root, "runs", "_report_data.json"), encoding="utf-8") as f:
            data = json.load(f)
        paired = {r["arm"]: r for r in data["paired"]}
        candidates = set(arm_names) - {cfg["base_arm"]}
        min_items, min_clusters = data["meta"].get("min_items", 30), data["meta"].get("min_clusters", 10)
        gate_problems = gate_verdict_errors(data)
        results.append(check(f"report: 低于样本门槛（{min_items} 题/{min_clusters} 簇）的候选臂不会被判「是」",
                             not gate_problems, "；".join(gate_problems) or "全部守门"))
        gate_met, ni_bad = verdict_mismatches(data)
        _gate_desc = "；".join(f"{arm}: {r.get('n_items')} 题/{r.get('n_clusters')} 簇" for arm, r in paired.items())
        if a.tasks >= min_items:
            # 大样本演练：必须真正跨过门槛，才能验证正式「是」这条路径
            results.append(check(f"report: 演练题量达到正式门槛（≥{min_items} 题、≥{min_clusters} 簇）", gate_met,
                                 _gate_desc + f"（--tasks {a.tasks}；不足请加大 --tasks）"))
        else:
            results.append(check("report: 小样本演练确实低于正式门槛（用于验证不给「是」）", not gate_met, _gate_desc))
        results.append(check("report: non_inferior 实际判定值与门槛/负对照一致（"
                             + ("达到门槛：同解臂「是」、空答卷臂「未能证明」" if gate_met else "低于门槛：样本不足，不下结论") + "）",
                             not ni_bad and set(paired) == candidates,
                             "；".join(ni_bad) or ",".join(f"{arm}={paired[arm].get('non_inferior')}" for arm in sorted(paired))))
        results.append(check("report: 核对正式题单、运行条件与服务端模型",
                             data["meta"]["planned_n_items"] == data["meta"]["scorecard_n_items"] == n_keep
                             and data["meta"]["same_runs"] and all(not r["design_issues"] for r in paired.values())
                             and data["meta"]["served_models"] == {arm: ["DeepSeek-V4.1-Flash-1017"] for arm in arm_names}))
        results.append(check("report: 逐臂费用与 token 均为基准的 1 倍，覆盖全部题",
                             set(paired) == candidates and all(
                                 r["cost_ratio"] == r["tok_ratio"] == 1 and r["cost_n_items"] == n_keep
                                 for r in paired.values())))
        if a.three_arm:
            results.append(check("report: 空答卷落后、同解臂持平、两次比较校正至 97.5%",
                                 paired.get("empty", {}).get("delta_pp") == -100 and
                                 paired.get("ptc", {}).get("delta_pp") == 0 and
                                 data["meta"]["decision_conf"] == .975))

        # 快照 / --baseline 与评分卡 --adjust 的关键分支（审计 S-F3 覆盖缺口）
        snap_path = os.path.join(side, "baseline_std.json")
        p_snap = run(root, "snapshot", ["--arm", cfg["base_arm"], "--out", snap_path])
        snap = json.load(open(snap_path, encoding="utf-8")) if os.path.exists(snap_path) else {}
        snap_records = snap.get("records") or []
        results.append(check("snapshot: 冻结基准臂并保留事件级诊断",
                             p_snap.returncode == 0 and snap.get("arm") == cfg["base_arm"]
                             and snap.get("events_saved") is True and snap.get("n_tasks") == n_keep
                             and len(snap_records) == n_keep * 4
                             and all(isinstance(r.get("events"), dict) for r in snap_records),
                             f"rc={p_snap.returncode} {snap.get('n_tasks')} 题 / {len(snap_records)} 条"))
        base_json = os.path.join(side, "_baseline_report.json")
        p_base = subprocess.run([PY, os.path.join(root, "bench", "analyze.py"), "--runs", os.path.join(root, "runs"),
                                 "--base", cfg["base_arm"], "--baseline", snap_path, "--json-out", base_json,
                                 "--out", os.path.join(side, "_baseline_report.md")],
                                cwd=root, capture_output=True, encoding="utf-8", errors="replace", env=child_env)
        bdata = json.load(open(base_json, encoding="utf-8")) if os.path.exists(base_json) else {}
        bpaired = {r["arm"]: r for r in bdata.get("paired", [])}
        _cmp_keys = ("n_items", "n_clusters", "delta_pp", "item_ci", "cluster_ci", "non_inferior",
                     "tok_ratio", "cost_ratio", "cost_n_items", "wall_n_items")
        _pdiff = [f"{arm}.{k}: {paired[arm].get(k)!r} != {bpaired.get(arm, {}).get(k)!r}"
                  for arm in paired for k in _cmp_keys if paired[arm].get(k) != bpaired.get(arm, {}).get(k)]
        results.append(check("baseline: 冻结快照与直接报告逐臂关键字段一致",
                             p_base.returncode == 0 and not _pdiff and set(bpaired) == set(paired),
                             "；".join(_pdiff[:4]) or f"{len(bpaired)} 个候选臂 × {len(_cmp_keys)} 字段"))
        _ev_keys = ("ev_tool_calls", "ev_tool_dur_s", "ev_tool_errors", "pruned_count", "reread_after_prune",
                    "real_comp_events", "llm_retries", "event_read_errors")
        _base_arm = cfg["base_arm"]
        _dd, _bd = data["diagnostics"].get(_base_arm, {}), bdata.get("diagnostics", {}).get(_base_arm, {})
        _ediff = [k for k in _ev_keys if _dd.get(k) != _bd.get(k)]
        results.append(check("baseline: 冻结快照保留基准臂的事件级工具/裁切/压缩诊断，且与直接报告一致",
                             p_base.returncode == 0 and not _ediff and (_bd.get("ev_tool_calls") or 0) > 0
                             and bdata.get("meta", {}).get("baseline_notes")
                             and any("使用冻结基线快照" in n for n in bdata["meta"]["baseline_notes"]),
                             ("诊断字段不一致：" + "、".join(_ediff)) if _ediff else
                             f"ev_tool_calls={_bd.get('ev_tool_calls')} pruned={_bd.get('pruned_count')}"))
        sc_holm = os.path.join(side, "scorecard_holm")
        p_h = subprocess.run([PY, os.path.join(root, "bench", "scorecard.py"), "--runs", os.path.join(root, "runs"),
                              "--base", cfg["base_arm"], "--out", sc_holm, "--adjust", "holm"],
                             cwd=root, capture_output=True, encoding="utf-8", errors="replace", env=child_env)
        sh = json.load(open(sc_holm + ".json", encoding="utf-8")) if os.path.exists(sc_holm + ".json") else {}
        shr = sh.get("result") or {}
        sadj = shr.get("adjust") or {}
        snt = sadj.get("n_tests", 0)
        _h_md = open(sc_holm + ".md", encoding="utf-8").read() if os.path.exists(sc_holm + ".md") else ""
        _holm_infos = [it for info in (shr.get("delta_info") or {}).values() for it in info.values()]
        _holm_ok = (p_h.returncode == 0 and sh.get("adjust") == "holm" and snt > 0
                    and abs(sadj.get("delta_conf", 0) - (1 - 0.05 / snt)) < 1e-9
                    and "Holm" in _h_md and bool(_holm_infos)
                    and all(it.get("p_adj", -1) >= it.get("p", 1) - 1e-12 for it in _holm_infos))
        results.append(check("scorecard: --adjust holm 校正 p 值并按 Bonferroni 水平放宽 Δ 区间",
                             _holm_ok, f"rc={p_h.returncode} n_tests={snt} delta_conf={sadj.get('delta_conf')}"))
        sc_base = os.path.join(side, "scorecard_base")
        p_b = subprocess.run([PY, os.path.join(root, "bench", "scorecard.py"), "--runs", os.path.join(root, "runs"),
                              "--base", cfg["base_arm"], "--out", sc_base, "--baseline", snap_path,
                              "--adjust", "bonferroni"],
                             cwd=root, capture_output=True, encoding="utf-8", errors="replace", env=child_env)
        sb = json.load(open(sc_base + ".json", encoding="utf-8")) if os.path.exists(sc_base + ".json") else {}
        sbr = sb.get("result") or {}
        _b_md = open(sc_base + ".md", encoding="utf-8").read() if os.path.exists(sc_base + ".md") else ""
        _b_infos = [it for info in (sbr.get("delta_info") or {}).values() for it in info.values()]
        _axes_same = _close(shr.get("axes"), sbr.get("axes"))
        _b_ok = (p_b.returncode == 0 and sb.get("adjust") == "bonferroni" and "Bonferroni" in _b_md
                 and bool(_b_infos) and all(abs(it.get("p_adj", -1) - min(1.0, it.get("p", 0) * snt)) < 1e-9
                                             for it in _b_infos)
                 and _axes_same and _close(shr.get("overall"), sbr.get("overall"))
                 and _close(shr.get("dims"), sbr.get("dims")))
        results.append(check("scorecard: --baseline 冻结快照重算与 live 结果一致，--adjust bonferroni 给出校正 p 值",
                             _b_ok, f"rc={p_b.returncode} axes={'一致' if _axes_same else '不一致'} n_tests={snt}"))

        # 重评不能只比总分或把重复 rid 折叠掉；同时核对格子、成绩、判分标准和请求数。
        def grade_signatures(rows):
            fields = ("rid", "arm", "task_id", "task_sha", "rep", "status", "pass", "frac", "grading_id")
            return sorted(tuple(r.get(k) for k in fields) for r in rows)

        def requests():
            return sum(len(jl(f)) for f in glob.glob(os.path.join(root, "runs", "usage_*.jsonl")))

        before = requests(), api.post_count
        regraded = run(root, "grade", ["--runs", "runs", "--regrade"])
        after = [r for f in glob.glob(os.path.join(root, "runs", "results_*.jsonl")) for r in jl(f)]
        results.append(check("重评: 不重跑模型，结果逐条一致", regraded.returncode == 0
                             and exact_grid(after, arm_names, kept_ids, 4)
                             and grade_signatures(final) == grade_signatures(after) and (requests(), api.post_count) == before,
                             f"{len(after)} 条"))
        # manual 模式——只作答不评分，之后单独 grade
        cfgp = os.path.join(root, "config.json"); cj = json.load(open(cfgp, encoding="utf-8"))
        cj["grading"] = "manual"; json.dump(cj, open(cfgp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        tid0 = min(kept_ids)
        forgot = run(root, "forget", [tid0])
        p1 = run(root, "stage1", ["--only", tid0, "--max-new", str(len(arm_names) * 2)])
        r_mid = [r for f in glob.glob(os.path.join(root, "runs", "results_*.jsonl")) for r in jl(f) if r["task_id"] == tid0]
        a_mid = [r for f in glob.glob(os.path.join(root, "runs", "attempts_*.jsonl")) for r in jl(f) if r["task_id"] == tid0]
        manual = run(root, "grade", ["--runs", "runs"])
        r_end = [r for f in glob.glob(os.path.join(root, "runs", "results_*.jsonl")) for r in jl(f) if r["task_id"] == tid0]
        _want = len(arm_names) * int(cfg["stages"]["stage1"]["rep_to"])  # 原来写死 8（内部 4 臂时代的数）
        results.append(check("manual: 作答后没有分数、grade 之后才有", forgot.returncode == p1.returncode == manual.returncode == 0 and len(a_mid) == _want and not r_mid and len(r_end) == _want,
                             f"作答 {len(a_mid)}、评分前 {len(r_mid)}、评分后 {len(r_end)}"))
        cj["grading"] = "after"; json.dump(cj, open(cfgp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)

        # 负向用例：手工塞一条 leak_blocked，确认它不进正确率
        f0 = sorted(glob.glob(os.path.join(root, "runs", "results_std_r*.jsonl")))[0]
        with open(f0, "a", encoding="utf-8") as f:
            f.write(json.dumps({"arm": "std", "task_id": "FAKE-BLOCKED", "rep": 0, "rid": "x", "dimension": "知识",
                                "source": "x", "stratum": "x", "role": "main", "status": "leak_blocked",
                                "wall_s": 0.1, "pass": False, "frac": 0.0, "detail": {}, "tag": "x",
                                "experiment": final[0]["experiment"], "graded": False}) + "\n")
        neg_path = os.path.join(root, "runs", "_negative_report.json")
        p = subprocess.run([PY, os.path.join(root, "bench", "analyze.py"), "--runs", os.path.join(root, "runs"),
                            "--base", "std", "--json-out", neg_path], cwd=root, capture_output=True, encoding="utf-8", env=child_env)
        with open(neg_path, encoding="utf-8") as f:
            neg = json.load(f)
        results.append(check("analyze: 被拦下的运行不计入正确率（只在健康度表里）",
                             p.returncode == 0 and any(h["arm"] == "std" and h["blocked"] == 1 for h in neg["health"])
                             and any(o["arm"] == "std" and o["n"] == n_keep * 4 - 2 for o in neg["overview"])))
        results.append(check("status: 命令成功", run(root, "status").returncode == 0))
    print("\n======= 演练结论 =======")
    print(f"通过 {sum(results)}/{len(results)} 项")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
