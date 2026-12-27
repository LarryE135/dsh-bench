#!/usr/bin/env python3
"""评分阶段：读作答记录 attempts_*.jsonl，给每份存档的答卷判分，写 results_*.jsonl。

为什么要和作答分开（通俗说法）：
- 考试时不该有标准答案在考场里。作答阶段从头到尾不解答案、不跑判分器；评分阶段才把答案逐题临时解出来。
- 判分器有 bug 或换了判分规则，只要重新评分（--regrade），不用花钱让模型重跑。
- 评分可以换一台工具齐全的机器做（比如桌面端作答、WSL 评分），各臂用同一台机器、同一套工具评，公平。

用法：python grade_runs.py --runs runs [--tasks ../tasks] [--regrade] [--prefix long-lb2-]
每份答卷存放在 <runs>/_logs/<随机ID>/work。判分在它的临时副本上做，存档本身不会被改，所以可以反复重评。
"""
import argparse, base64, glob, itertools, json, os, shutil, socket, subprocess, sys, tempfile, time

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import answers, external_suite, grade, integrity, isolation, outcomes, provenance  # noqa: E402

TASKS = os.path.join(os.path.dirname(HERE), "tasks")


def _lines(fp):
    # 二进制逐行读、utf-8 严格解码（integrity.iter_jsonl）：最后一行被截断在多字节字符中间时
    # 文本模式 open() 迭代会抛 UnicodeDecodeError，把补评整个带崩；坏行 / 截断行 / 非对象行跳过
    yield from integrity.iter_jsonl(fp)


def _host():
    try:
        import isolation
        return isolation.host_platform({})
    except Exception:
        return sys.platform


def grade_lock(runs):
    """与作答、维护命令共用非阻塞跨进程锁。"""
    return integrity.ledger_lock(runs, "_grade.lock")


def _parse_native_score(obj):
    """容器里 grade.py 输出的是本判分器自己的结果 {pass, frac, detail, grading_id}：原样接收，只校验类型。
    （不走 external_score 的一致性检查：内置判分器 pass=false 而 frac=1 是正常情况，例如多交了文件。）"""
    if not isinstance(obj, dict) or not isinstance(obj.get("pass"), bool):
        raise ValueError("缺少布尔 pass")
    frac = grade.score_number(obj.get("frac", float(obj["pass"])), 1)
    detail = obj.get("detail") if isinstance(obj.get("detail"), dict) else {}
    out = {"pass": obj["pass"], "frac": frac, "detail": detail}
    if obj.get("grading_id"):
        out["grading_id"] = obj["grading_id"]
    return out


def _grade_in_docker(tdir, cp, image=None, grader_version=None):
    """Docker 判分。

    - 编程题（会运行被测代码，审计 G-04）：判分进程留在宿主机，把本题隐藏测试读进内存后删掉答案视图；
      被测代码在只挂了判分临时目录（答卷副本 + 测试脚手架）的一次性断网容器里运行，容器里没有 /task、
      没有 _answers.bin；期望输出不进容器，比对在宿主机判分进程里做。
    - 其它题（不运行被测代码）：审计 G-F04 —— 容器里只挂脱敏后的 /task（公开题面/输入，绝无 hidden/）；
      隐藏真值留在宿主判分进程内存，经 stdin 以 base64 传给容器里的 --stdin-grade 入口。容器内不存在
      golden/answer.json，交付物软链无从指向真值；判分器读隐藏材料走 _hidden_bytes 内存快照。"""
    task = external_suite.load_task_dir(tdir)
    if task is not None and task.get("grader") in grade.CODE_GRADERS:
        runner = grade.DockerRunner(image or isolation.IMAGE, extra_args=isolation.docker_user())
        return grade.grade(tdir, cp, runner=runner, grader_version=grader_version)
    name = f"wk-grade-{isolation.new_id()}"
    stage = tempfile.mkdtemp(prefix="dshb_grade_pub_")
    try:
        with answers.view(tdir) as v:
            vtask = external_suite.load_task_dir(v)
            hidden = grade._snapshot_hidden(v) if os.path.isdir(os.path.join(v, "hidden")) else {}
            gid = grade._grading_id(vtask, hidden, grader_version)
            for nm in sorted(os.listdir(v)):  # 只拷公开内容；hidden/ 与临时残留一律不进容器
                if nm == "hidden" or nm.startswith("."):
                    continue
                src, dst = os.path.join(v, nm), os.path.join(stage, nm)
                if os.path.isdir(src):
                    shutil.copytree(src, dst, symlinks=False,
                                    ignore=lambda d, names: [n for n in names if os.path.islink(os.path.join(d, n))])
                else:
                    shutil.copy2(src, dst)
        payload = json.dumps({
            "hidden": {k: base64.b64encode(b).decode("ascii") for k, b in hidden.items()},
            "grading_id": gid, "grader_version": grader_version,
        }, ensure_ascii=False)
        cmd = [
            # docker run needs -i to forward the in-memory payload to --stdin-grade.
            "docker", "run", "--rm", "-i", "--name", name, "--network", "none",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only",
            *isolation.docker_user(), *grade.docker_resource_args(),
            "--tmpfs", f"/tmp:rw,size={grade.DOCKER_TMP_SIZE}",
            "-e", "HOME=/tmp", "-e", "DSHB_NODEKIT=/opt/nodekit", "-e", "PYTHONUTF8=1",
            "-v", f"{HERE}:/app:ro",
            "-v", f"{stage}:/task:ro",
            "-v", f"{cp}:/work:rw",
            "-w", "/work",
            image or isolation.IMAGE,
            "python3", "/app/grade.py", "--stdin-grade", "/task", "/work",
        ]
        try:
            p = subprocess.run(cmd, input=payload, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=420)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            isolation.docker("rm", "-f", name, timeout=15)
            raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    out = (p.stdout or "").strip().splitlines()
    if p.returncode != 0 or not out:
        return grade.result(False, grader_error=f"docker_grade rc={p.returncode}: {(p.stderr or p.stdout)[-240:]}")
    try:
        return _parse_native_score(json.loads(out[-1]))
    except Exception as ex:
        return grade.result(False, grader_error=f"docker_grade_json: {ex!r}")


def _task_uses_external_cmd(tdir, grader_cmd=None):
    task = external_suite.load_task_dir(tdir, grader_cmd=grader_cmd)
    return task is not None and task.get("grader") == "external_cmd"


def _expected_grading_id(tdir, grader_cmd=None, grader_version=None):
    """当前题目 + 判分器 + 隐藏真值应得的 grading_id（与 grade.grade / _grade_in_docker 的写入口径一致）。
    审计 G-F08：done/regrade 用它比对结果行的 grading_id，判分规则/隐藏测试/金标变了不会静默复用旧成绩。"""
    try:
        with answers.view(tdir) as v:
            hidden = grade._snapshot_hidden(v) if os.path.isdir(os.path.join(v, "hidden")) else {}
            task = external_suite.load_task_dir(v, grader_cmd=grader_cmd)
            return grade._grading_id(task, hidden, grader_version)
    except Exception:
        return None


def _suite_catalog(tasks_dir, grader_cmd=None):
    """加载目标题库的题号→目录/指纹/题源索引，用于在评分和重评时精确界定套件范围。"""
    tasks_abs = os.path.abspath(tasks_dir)
    is_ext = os.path.normcase(tasks_abs) != os.path.normcase(os.path.abspath(TASKS))
    by_id = {}
    if os.path.isdir(tasks_abs):
        for t in external_suite.load_tasks_from_dir(tasks_abs, split="all", grader_cmd=grader_cmd):
            tdir = t["_task_dir"]
            sha, accepted = external_suite.grading_fingerprints(t, tdir)
            by_id[t["task_id"]] = {
                "task": t,
                "tdir": tdir,
                "sha": sha, "accepted": accepted,
                "source": t.get("source"),
            }
    return by_id, is_ext


def _record_scope_status(rec, catalog, is_ext, legacy_unhashed="auto", att_by_rid=None):
    """判定记录是否属于当前 --tasks 套件。
    返回 (matched: bool, reason: str)：
      - 'match'：指纹匹配（或显式允许的无指纹旧记录）
      - 'not_in_suite'：题号不在目标套件中
      - 'sha_mismatch'：记录带有不同的 task_sha，属于其它套件或旧版本题目
      - 'unhashed_skipped'：旧记录缺少 task_sha，按当前策略跳过
    """
    tid = rec.get("task_id")
    info = catalog.get(tid)
    if not info:
        return False, "not_in_suite"
    rsha = rec.get("task_sha")
    if not rsha and att_by_rid and rec.get("rid") in att_by_rid:
        rsha = att_by_rid[rec["rid"]].get("task_sha")
    if rsha:
        if rsha in info["accepted"]:
            return True, "match"
        return False, "sha_mismatch"
    # 没有 task_sha 的旧记录：按显式策略处理
    if legacy_unhashed == "skip":
        return False, "unhashed_skipped"
    if legacy_unhashed == "include":
        return True, "match"
    # auto：内置 tasks/ 且题源一致（或旧记录未记 source）时兼容；外部套件默认跳过，防止跨套件误覆盖
    if is_ext:
        return False, "unhashed_skipped"
    if info.get("source") and rec.get("source") and rec.get("source") != info.get("source"):
        return False, "unhashed_skipped"
    return True, "match"


def _needs_regrading(row):
    return (row.get("status") == "work_missing" or "grader_error" in (row.get("detail") or {})
            or row.get("grade_status") == "structural_only")


_GRADE_FIELDS = ("pass", "frac", "detail", "graded_at", "graded_on", "grader_node", "grading_id")


def _as_attempt(row):
    """把一条结果行还原成待评分的作答记录：去掉评分字段；结构兜底留下的“未评分”标记也去掉（它不是作答状态）。"""
    x = {k: v for k, v in row.items() if k not in _GRADE_FIELDS}
    if x.pop("grade_status", None) == "structural_only":
        x.pop("graded", None)
        x.pop("structural_pass", None)
    return x


def _save_legacy_attempts(runs, attempts):
    """替换唯一的即时评分前先持久化作答，补评再次缺归档也不能丢掉原始退出状态。"""
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=runs,
                                     prefix="attempts_legacy_", suffix=".tmp", delete=False) as f:
        for attempt in attempts:
            f.write(json.dumps(attempt, ensure_ascii=False) + "\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(f.name, os.path.splitext(f.name)[0] + ".jsonl")


def _replace_failed_results(path, rid, replacement=None, *, needs_grade=_needs_regrading):
    """Atomically replace failed grades, preserving other attempts and raw log lines."""
    tmp = path + ".retry.tmp"
    # 原始行按字节原样保留（含解析不了的坏行 / 截断行），只替换同 rid 的失败评分；不用文本模式读，
    # 避免末行截断在多字节字符中间时 UnicodeDecodeError（与 integrity.iter_jsonl 同口径）
    with open(tmp, "wb") as dst:
        for raw, row in integrity.iter_jsonl_raw(path):
            row = row if isinstance(row, dict) else {}
            if row.get("rid") != rid or not needs_grade(row):
                dst.write(raw + b"\n")
        if replacement is not None:
            dst.write((json.dumps(replacement, ensure_ascii=False) + "\n").encode("utf-8"))
    os.replace(tmp, path)


def grade_one(att, tasks_dir, runs_dir, use_docker=False, grader_cmd=None, catalog=None,
              grader_version=None, image=None):
    """一条作答记录 → 一条结果记录（作答字段原样保留，补上 pass/frac/detail 和评分信息）。"""
    r = dict(att)
    r["graded_at"] = time.time(); r["grader_node"] = socket.gethostname()
    if att.get("graded") is False:  # 没真正跑过（被拦下 / 崩溃 / dry），不判分
        r["graded_on"] = _host() + ("+docker" if use_docker else "")
        r.update({"pass": False, "frac": 0.0})
        r["detail"] = att.get("detail") or {"skipped": att.get("status")}
        return r
    info = catalog.get(att["task_id"]) if isinstance(catalog, dict) else None
    tdir = info["tdir"] if info else os.path.join(tasks_dir, att["task_id"])
    if not os.path.isdir(tdir) and os.path.isdir(tasks_dir):
        for _t in external_suite.load_tasks_from_dir(tasks_dir, split="all", grader_cmd=grader_cmd):
            if _t["task_id"] == att["task_id"]:
                tdir = _t["_task_dir"]
                break
    work = os.path.join(runs_dir, "_logs", att["rid"], "work")
    if not os.path.isdir(tdir) or not os.path.isdir(work):
        r["graded_on"] = _host() + ("+docker" if use_docker else "")
        r.update({
            "pass": False, "frac": 0.0, "graded": False, "status": "work_missing",
            "detail": {
                "grader_error": "work_missing",
                "error": "题目目录或答卷存档不存在",
                "task_dir": os.path.isdir(tdir),
                "work": os.path.isdir(work),
            },
        })
        return r
    # 指纹二次防线：即使直接调用 grade_one，也不能拿另一套题的答案去判不同 task_sha 的答卷
    att_sha = att.get("task_sha")
    if att_sha:
        accepted = info["accepted"] if info else None
        if accepted is None:
            _loaded_t = external_suite.load_task_dir(tdir, grader_cmd=grader_cmd)
            if _loaded_t is not None:
                _, accepted = external_suite.grading_fingerprints(_loaded_t, tdir)
        if accepted and att_sha not in accepted:
            raise ValueError(
                f"题目指纹不匹配（task_id={att['task_id']}，作答 task_sha={att_sha}，目标题库指纹={sorted(accepted)}）："
                f"拒绝按另一套题的标准评分。"
            )
    if info and att_sha:
        r["task_sha"] = info["sha"]
    if use_docker and _task_uses_external_cmd(tdir, grader_cmd=grader_cmd):
        raise ValueError(
            "不支持 --docker 与外部判分器（--grader-cmd / external_grader_cmd / external_cmd）混用："
            "外部判分请显式使用 --host，或选用内置判分器。"
        )
    tmp = tempfile.mkdtemp(prefix="dshb_regrade_")
    try:
        cp = os.path.join(tmp, "work")
        shutil.copytree(work, cp, symlinks=True)  # 在副本上判：判分器会往目录里放测试、跑代码，存档要保持原样
        if use_docker:
            r["graded_on"] = _host() + "+docker"
            g = _grade_in_docker(tdir, cp, image=image, grader_version=grader_version)
        else:
            r["graded_on"] = _host()
            g = grade.grade(tdir, cp, grader_cmd=grader_cmd, grader_version=grader_version)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    r.update({"pass": g["pass"], "frac": g["frac"], "detail": g["detail"],
              "grading_id": g.get("grading_id")})
    return outcomes.normalize(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", required=True); ap.add_argument("--tasks", default=TASKS)
    ap.add_argument("--regrade", action="store_true", help="已评过的也重新评（仅限当前 --tasks 套件范围，旧结果先备份）")
    ap.add_argument("--prefix", nargs="+", help="只评这些题号前缀")
    modes = ap.add_mutually_exclusive_group()
    modes.add_argument("--docker", action="store_true", help="在 --network none 一次性容器内隔离判分")
    modes.add_argument("--host", action="store_true", help="明确选择在宿主机判分（用于受信任的外部判分器）")
    ap.add_argument("--experiment", help="只评指定的实验标识")
    ap.add_argument("--image", help=argparse.SUPPRESS)
    ap.add_argument("--grader-cmd", default=None, help="外部判分器命令模板（也可在 config.json 设 external_grader_cmd）")
    ap.add_argument("--config", default=None, help="可选配置文件路径，用于读取 external_grader_cmd")
    ap.add_argument("--time-scale", type=float, default=None,
                    help="编程题判分时限的机器系数（默认 1；慢机可用 python bench/grade.py --calibrate 测出建议值）。"
                         "也可在 config.json 设 grade_time_scale 或设环境变量 DSHB_GRADE_TIME_SCALE；≠1 时写进 grading_id")
    ap.add_argument("--legacy-unhashed", choices=["auto", "include", "skip"], default="auto",
                    help="缺少 task_sha 的旧记录处理策略：auto（内置题库按题源兼容、外部套件默认跳过）/ include（纳入）/ skip（一律跳过）")
    a = ap.parse_args()
    grader_cmd = a.grader_cmd
    if isinstance(grader_cmd, str) and grader_cmd.strip().startswith("["):
        try:
            grader_cmd = json.loads(grader_cmd)
        except Exception:
            pass
    cfg = {}
    if a.config and os.path.isfile(a.config):
        with open(a.config, encoding="utf-8") as f:
            cfg = json.load(f)
    grader_cmd = grader_cmd or cfg.get("external_grader_cmd")
    scale = a.time_scale if a.time_scale is not None else cfg.get("grade_time_scale")
    if scale is not None:
        os.environ["DSHB_GRADE_TIME_SCALE"] = str(scale)
    if os.environ.get("DSHB_GRADE_TIME_SCALE"):
        try:
            print(f"编程题判分时限系数：{grade.time_scale()}")
        except RuntimeError as ex:
            raise SystemExit(str(ex))
    runs = os.path.abspath(a.runs)
    with grade_lock(runs):
        integrity.require_intact(runs, regrade=a.regrade)
        return grade_directory(a, cfg, runs, grader_cmd)


def grade_directory(a, cfg, runs, grader_cmd):
    def docker_for(row):
        attempt = att_by_rid.get(row.get("rid"), {})
        return not a.host and (a.docker or row.get("isolation") == "docker"
                               or attempt.get("isolation") == "docker" or cfg.get("isolation") == "docker")

    gid_cache = {}

    def expected_gid(tid):
        if tid not in catalog:
            return None
        if tid not in gid_cache:
            gid_cache[tid] = _expected_grading_id(catalog[tid]["tdir"], grader_cmd, cfg.get("external_grader_version"))
        return gid_cache[tid]

    def needs_grade(row):
        if _needs_regrading(row):
            return True
        if docker_for(row) and row.get("graded") is not False and not str(row.get("graded_on", "")).endswith("+docker"):
            return True
        if row.get("graded") is False:
            return False
        # 审计 G-F08：已评分结果必须与当前题目/判分器/隐藏真值算出的 grading_id 一致，否则视为待重评
        tid = row.get("task_id")
        if tid not in catalog:
            return False
        task = catalog[tid]["task"]
        if task.get("grader") == "external_cmd" and not (
                cfg.get("external_grader_version") or task.get("grader_version") or os.environ.get("DSHB_EXTERNAL_GRADER_VERSION")):
            return True  # 未声明动态依赖版本时，重新判已有答卷，绝不重新请求模型。
        want = expected_gid(tid)
        return not want or row.get("grading_id") != want

    def selected(row):
        return not a.experiment or provenance.experiment_id(row) == a.experiment

    def incompatible(rows):
        return any(r.get("graded") is not False and docker_for(r)
                   and catalog[r["task_id"]]["task"]["grader"] == "external_cmd" for r in rows)

    catalog, is_ext = _suite_catalog(a.tasks, grader_cmd=grader_cmd)
    all_atts = []
    for fp in sorted(glob.glob(os.path.join(runs, "attempts_*.jsonl"))):
        all_atts += list(_lines(fp))
    # 归档只有 _logs/<rid>/work。合并目录若令不同作答共用 rid，不能猜测该判哪份，尤其不能先删旧成绩。
    res_files = sorted(glob.glob(os.path.join(runs, "results_*.jsonl")))
    owners = {}
    for row in itertools.chain(all_atts, *(_lines(fp) for fp in res_files)):
        rid = row.get("rid")
        key = outcomes.attempt_key(row)
        if rid and owners.setdefault(rid, key) != key:
            print(f"✘ 同一 rid={rid} 对应不同作答，请先分离运行目录，再评分。")
            return 2
    # 同一作答的复制行只评分一次，保留首次记录。
    unique = {}
    for row in all_atts:
        if row.get("rid"):
            unique.setdefault(row["rid"], row)
    if len(unique) != len(all_atts):
        print(f"去重：{len(all_atts)} 条作答中保留 {len(unique)} 个不同 rid")
    all_atts = list(unique.values())
    att_by_rid = unique

    atts = []
    skip_counts = {"not_in_suite": 0, "sha_mismatch": 0, "unhashed_skipped": 0}
    for x in all_atts:
        if not selected(x) or (a.prefix and not any(x.get("task_id", "").startswith(p) for p in a.prefix)):
            continue
        matched, reason = _record_scope_status(x, catalog, is_ext, legacy_unhashed=a.legacy_unhashed, att_by_rid=att_by_rid)
        if matched:
            atts.append(x)
        else:
            skip_counts[reason] = skip_counts.get(reason, 0) + 1

    att_rids = {x.get("rid") for x in atts}
    if a.regrade:
        # 先按所选套件指纹 + --prefix + --legacy-unhashed 精确确定重评范围，再备份并只替换范围内的成绩
        regrade_skip = {"not_in_suite": 0, "sha_mismatch": 0, "unhashed_skipped": 0}
        plan_writes = []
        extra_atts = []
        removed_count = 0
        gid_changed = 0
        missing_work_keep = []
        for fp in res_files:
            keep = []
            fp_removed = 0
            for raw, r in integrity.iter_jsonl_raw(fp):
                if not isinstance(r, dict):
                    keep.append(raw)
                    continue
                pref_ok = (not a.prefix) or any(r.get("task_id", "").startswith(p) for p in a.prefix)
                in_scope, reason = _record_scope_status(r, catalog, is_ext, legacy_unhashed=a.legacy_unhashed, att_by_rid=att_by_rid)
                hit = pref_ok and in_scope and selected(r)
                if hit:
                    want = expected_gid(r.get("task_id"))
                    if want and r.get("grading_id") is not None and r.get("grading_id") != want:
                        gid_changed += 1
                if pref_ok and not in_scope:
                    regrade_skip[reason] = regrade_skip.get(reason, 0) + 1
                rid = r.get("rid")
                if not hit:
                    keep.append(raw)
                    continue
                # 缺归档的重评不能把当前有效成绩换成 work_missing。保留旧有效行，另记失败；
                # 等归档恢复后再显式 --regrade。旧结果本来就没有有效分数时才走原替换流程。
                rid0 = r.get("rid")
                archive = os.path.join(runs, "_logs", str(rid0), "work") if rid0 else None
                if rid0 and not os.path.isdir(archive) and outcomes.usable(r) and not needs_grade(r):
                    missing_work_keep.append({"rid": rid0, "task_id": r.get("task_id"),
                                              "reason": "work_missing", "at": time.time()})
                    keep.append(raw)
                    continue
                if not rid or (rid not in att_rids and r.get("status") == "work_missing"):
                    print(f"✘ {r.get('task_id')} 缺少原始作答标识或状态，请先恢复作答记录；未改动旧成绩。")
                    return 2
                if rid not in att_rids:
                    # 即时判分没有 attempts。即使归档丢失，也必须备份旧分并保留原作答状态，
                    # 由 grade_one 报 work_missing；恢复 work 后普通 grade 即可补评。
                    extra_atts.append(_as_attempt(r))
                    att_rids.add(rid)
                fp_removed += 1
            if fp_removed:
                plan_writes.append((fp, keep))
                removed_count += fp_removed
        if incompatible(atts) or incompatible(extra_atts):
            print("✘ 所选答卷包含需要在 Docker 中运行的外部判分器。外部判分请显式使用 --host。")
            return 2
        if plan_writes:
            bak = tempfile.mkdtemp(prefix=f"_regrade_backup_{time.strftime('%Y%m%d-%H%M%S')}_", dir=runs)
            for fp in res_files:
                shutil.copy(fp, bak)
            if extra_atts:
                _save_legacy_attempts(runs, extra_atts)
                atts.extend(extra_atts)
            for fp, keep in plan_writes:
                integrity.rewrite_jsonl(fp, keep)
            print(f"旧结果已备份到 {os.path.relpath(bak, runs)}/（替换范围内 {removed_count} 条）")
        if gid_changed:
            print(f"重评提示：{gid_changed} 条旧结果的 grading_id 与当前题目/判分器/隐藏真值不一致（判分规则或金标已变化）")
        if regrade_skip["sha_mismatch"] or regrade_skip["unhashed_skipped"]:
            parts = []
            if regrade_skip["sha_mismatch"]:
                parts.append(f"指纹不同跳过 {regrade_skip['sha_mismatch']} 条")
            if regrade_skip["unhashed_skipped"]:
                parts.append(f"无指纹旧记录跳过 {regrade_skip['unhashed_skipped']} 条（如需纳入请加 --legacy-unhashed include）")
            print("重评范围隔离：" + "；".join(parts))
        if missing_work_keep:
            # 单独的失败账，不改 results/attempts：当前有效版本继续参与报表，失败可审计。
            for _failed in missing_work_keep:
                integrity.append_jsonl(os.path.join(runs, "_regrade_failures.jsonl"), _failed)
            for x in missing_work_keep:
                print(f"  ! {x['task_id']}（rid={x['rid']}）找不到答卷归档，重评失败；保留原有效成绩，未写入 work_missing。")

    if skip_counts["sha_mismatch"] or skip_counts["unhashed_skipped"]:
        parts = []
        if skip_counts["sha_mismatch"]:
            parts.append(f"作答指纹与当前题库不同跳过 {skip_counts['sha_mismatch']} 条")
        if skip_counts["unhashed_skipped"]:
            parts.append(f"无指纹旧作答跳过 {skip_counts['unhashed_skipped']} 条（如需纳入请加 --legacy-unhashed include）")
        print("评分范围过滤：" + "；".join(parts))

    latest = {}
    retry_paths = {}
    for fp in res_files:
        for r in _lines(fp):
            # work_missing 不占位：归档目录恢复后重新运行普通 grade 即可补评
            if selected(r) and needs_grade(r):
                retry_paths.setdefault(r.get("rid"), set()).add(fp)
            rid = r.get("rid")
            if rid and selected(r) and (rid not in latest or outcomes.stamp(r) >= outcomes.stamp(latest[rid])):
                latest[rid] = r
    done = {rid for rid, row in latest.items() if not needs_grade(row)}

    if not a.regrade:
        gid_stale = 0
        for _rid, row in latest.items():
            if (row.get("rid") in att_rids and selected(row) and row.get("graded") is not False
                    and row.get("task_id") in catalog and not _needs_regrading(row)):
                want = expected_gid(row.get("task_id"))
                if want and row.get("grading_id") != want:
                    gid_stale += 1
        if gid_stale:
            print(f"评分规则/隐藏真值已变化（grading_id 不一致）：{gid_stale} 条旧结果将按当前规则重评")

    pending_legacy = []
    if not a.regrade:
        for rid, r in latest.items():
            if rid in att_rids or rid in done:
                continue
            if a.prefix and not any(r["task_id"].startswith(p) for p in a.prefix):
                continue
            matched, _ = _record_scope_status(r, catalog, is_ext, a.legacy_unhashed, att_by_rid)
            if not matched:
                continue
            if r.get("status") == "work_missing":
                print(f"✘ {r.get('task_id')} 缺少原始作答状态，请从备份恢复作答记录后再评分。")
                return 2
            pending_legacy.append(_as_attempt(r))
        atts.extend(pending_legacy)
    todo = [x for x in atts if x.get("rid") not in done]
    if incompatible(todo):
        print("✘ 所选答卷包含需要在 Docker 中运行的外部判分器。外部判分请显式使用 --host。")
        return 2
    if pending_legacy:
        _save_legacy_attempts(runs, pending_legacy)
    if not todo:
        print(f"{os.path.basename(runs)}：没有待评分的答卷。")
        if a.regrade and missing_work_keep:
            print(f"  重评有 {len(missing_work_keep)} 份因答卷归档缺失失败；旧有效成绩已保留，详见 _regrade_failures.jsonl。")
            return 1
        return 0
    print(f"{os.path.basename(runs)}：待评分 {len(todo)} 份（逐题串行，避免并行抢 CPU 让编程题超时）")
    n_pass = n_err = n_struct = 0; t0 = time.monotonic()
    for i, x in enumerate(todo, 1):
        try:
            r = grade_one(x, a.tasks, runs, use_docker=docker_for(x), grader_cmd=grader_cmd, catalog=catalog,
                          grader_version=cfg.get("external_grader_version"), image=a.image)
        except Exception as ex:  # 评分阶段的异常不影响作答记录，修好后再跑 grade 即可补评
            print(f"  ✘ {x.get('task_id')} {x.get('rid')} 评分异常：{type(ex).__name__}: {str(ex)[:150]}")
            n_err += 1; continue
        n_struct += r.get("grade_status") == "structural_only"
        is_err = ("grader_error" in (r.get("detail") or {})
                  or (x.get("graded", True) is not False and r.get("grade_status") != "structural_only"
                      and (r.get("graded") is False or r.get("status") == "work_missing")))
        n_pass += bool(r["pass"]); n_err += int(is_err)
        fp = os.path.join(runs, f"results_{r['arm']}_r{r['rep']}.jsonl")
        stale = retry_paths.get(r["rid"], set())
        if fp in stale:
            _replace_failed_results(fp, r["rid"], r, needs_grade=needs_grade)
        else:
            integrity.append_jsonl(fp, r)
        for old_path in stale - {fp}:
            _replace_failed_results(old_path, r["rid"], needs_grade=needs_grade)
        if i % 25 == 0 or i == len(todo):
            print(f"  已评 {i}/{len(todo)}，对 {n_pass}，用时 {time.monotonic() - t0:.0f}s")
    if n_struct:
        print(f"  注意：{n_struct} 份只做了公开结构校验（office_structural，没判数值真值），记为未评分、不进正确率。"
              "接上真值判分器（external_grader_cmd / --grader-cmd）后用 --regrade 重评。")
    if n_err:
        print(f"  注意：{n_err} 份判分器报错或答卷归档缺失（detail 里有 grader_error）。修好评分环境或恢复 _logs/<rid>/work 后重跑 grade。")
        return 1
    if a.regrade and missing_work_keep:
        print(f"  重评有 {len(missing_work_keep)} 份因答卷归档缺失失败；旧有效成绩已保留，详见 _regrade_failures.jsonl。")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
