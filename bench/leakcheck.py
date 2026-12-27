#!/usr/bin/env python3
"""泄漏自检：扫描“会交给被测 AI 的一切”，出现测试元信息关键词就报错。

扫描范围：
  prompt   —— 组装好的最终任务文本（prompting.render）
  path     —— 工作目录里每个文件/文件夹的相对路径；工作目录本身的绝对路径
  file     —— 工作目录里的文本文件内容；xlsx/docx/pptx 解压后的 XML（含作者、标题等元数据）
  env      —— 启动 DSH 时的环境变量（名字和值）
  launch   —— 启动命令行里的每个参数、覆盖层文件内容（覆盖层里的插件规则本身是对照臂的“处理”，单独标记为 treatment）
  git      —— 工作目录里不能有 .git（提交历史可能带元信息）

关键词分两级（见 HARD_TERMS / SOFT_TERMS）：硬拦截是答案、判分产物、题号、隐藏测试、私有真值库，任何位置命中都拦；
软词是测试 / 数据集 / 插件类普通词，在题面和工作目录内容里要人工放行，在运行环境（路径、环境变量、命令行）里只提示。
题目原文里“碰巧”出现的词（例如一道经济学选择题里的 benchmark），人工确认无害后写进 leak_allow.json 放行，必须写明理由。

用法：python leakcheck.py [--tasks ../tasks]      # 扫全部题目的提示词与工作目录（不含运行时环境）
      bench.py 每次启动 DSH 前还会对该次运行的工作目录、环境变量、命令行再扫一遍，命中就跳过该次并报错。
"""
import argparse, hashlib, json, os, re, stat, sys, zipfile

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

# 两级关键词（下游 #13 / #3 / 审计 G-20）
# 硬拦截 HARD：答案 / 判分产物 / 题号 / 隐藏测试 / 私有真值库 —— 出现在任何地方（题面、工作目录、路径、环境变量、
#   启动命令）都拦。路径分隔符算进去：/tmp/dshb_grade/g_x/hidden/tests.json、AppData\Local\Temp\dshb_grade 都命中。
# 软提示 SOFT：测试 / 数据集 / 插件类普通词（bench、ops、arms、presets、needle、lcb、manifest、task_id…）。
#   在题面和工作目录内容里仍要逐条人工放行（leak_allow.json），因为它们可能透露“这是一道测试题”；
#   在运行环境（工作目录绝对路径、环境变量、启动命令、覆盖层）里只提示不拦——包解压在 D:\pkg\dsh-bench-v1.3.1、
#   用户名叫 Ops、路径里有 Workbench 都不该让整次运行跑不成。路径类命中只认完整的路径组件 / 词边界。
HARD_TERMS = [
    r"_answers(?:\.bin)?", r"answers?[ _-]?key", r"answer\.json", r"expected\.json", r"expected[ _-]?output",
    r"golden\.(?:xlsx[mx]?|xls|json|csv)\b", r"标准答案", r"参考答案", r"参考解",
    r"hidden[\\/ _-]+tests?", r"隐藏(?:的)?(?:单元)?测试", r"\btests\.json\b",
    r"dshb_grade", r"dshb_regrade", r"\bgrade(?:_runs)?\.py\b", r"\bscore_one(?:\.py)?\b", r"solution_ref(?:\.py)?",
    r"private_root", r"OFFICE_BENCH_PRIVATE", r"DSHB_PRIVATE_ROOT", r"DSHB_EXTERNAL_GRADER", r"DSHB_ANSWERS",
    r"the correct (?:option|answer|choice) is", r"正确(?:答案|选项)是",
    # 本仓库题号：code-lcb-3708、office-ssb-414-20、long-chain-12-1、know-mmlupro-1706、pipe-batch-logagg-0
    r"\b(?:code|office|long|know|pipe)-(?:lcb|poly|repo|ssb|self|lb2|needle|chain|mmlupro|ceval|gpqa|batch)-[a-z0-9_]+(?:-[a-z0-9_]+)*\b",
    r"\b(?:long-evidence|know-case|code-algo)-[a-z0-9_]+-[0-9]+\b",
]
SOFT_TERMS = [
    # 测试本身
    r"bench(?:mark)?s?", r"dsh-?bench", r"基准", r"评测", r"测评", r"对照", r"实验组", r"对照组", r"受试", r"被测",
    r"判分", r"评分", r"打分", r"graders?", r"grading", r"scor(?:e|ing)\s*card", r"leaderboard",
    r"golden", r"oracle", r"manifest", r"task_id", r"题号", r"题库", r"候补",
    r"calibrat\w*", r"预跑", r"leak", r"泄漏",
    # 对照臂与预设 / 插件类词汇
    r"\bops\b", r"presets?", r"预设", r"\barms?\b", r"对照臂", r"对照组臂",
    # 数据集 / 题源
    r"livecodebench", r"\blcb\b", r"aider", r"polyglot", r"exercism", r"spreadsheet-?bench", r"\bssb\b", r"mmlu",
    r"c-?eval", r"gpqa", r"longbench", r"\bruler\b", r"needle", r"swe-?bench", r"leetcode", r"atcoder", r"codeforces",
    r"huggingface", r"\bhf_",
]
TERMS = HARD_TERMS + SOFT_TERMS  # 兼容旧引用
HARD_RX = re.compile("|".join(f"(?:{t})" for t in HARD_TERMS), re.I)
SOFT_RX = re.compile("|".join(f"(?:{t})" for t in SOFT_TERMS), re.I)
# RX 只含硬拦截：isolation.clean_env、bench.py doctor 用它判断路径 / 环境变量值，
# 以前用全量词表，包目录 dsh-bench-v1.3.x、.venv 路径会被当成泄漏（下游 #3）。
RX = HARD_RX
# 路径里的软词只认完整组件：D:\pkg\dsh-bench-v1.3.1 里的 dsh-bench、/home/ops/x 里的 ops 才算；Workbench、quick-ops 不算
_COMPONENT_SOFT = re.compile(r"(?:^|[\\/_.\-\s])(?:" + "|".join(f"(?:{t})" for t in SOFT_TERMS) + r")(?=$|[\\/_.\-\s])", re.I)
# 运行环境类位置：软词只记提示，不拦
ENV_WHERE = ("path:<工作目录>", "env:", "launch:")
SOFT_NOTES = []  # 最近一次扫描里运行环境中的软命中（只提示）
TEXT_EXT = {".txt", ".md", ".py", ".js", ".mjs", ".cjs", ".json", ".csv", ".tsv", ".ini", ".cfg", ".toml", ".yml", ".yaml",
            ".log", ".ics", ".html", ".xml", ".sh", ".ps1", ".bat", ".ts", ".java", ".go", ".rs", ".c", ".cpp", ".h", ""}
ALLOW_PATH = os.path.join(HERE, "leak_allow.json")

# 审计 RT-02：所有对 agent 可写树/外部套件的遍历都必须走同一个安全遍历器。
# 不跟随符号链接/junction/reparse point，realpath 校验目标仍在根内，按 (st_dev, st_ino) 防目录自环，
# 并对文件数与读取字节数设上限（命中上限按异常记录，绝不静默忽略）。
SAFE_SCAN_MAX_FILES = 20000
SAFE_SCAN_MAX_BYTES = 256 * 1024 * 1024
SAFE_SCAN_MAX_FILE_BYTES = 50_000_000
SAFE_SCAN_MAX_DEPTH = 64
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def is_link_like(path, st=None):
    """symlink / NTFS junction / 其它 reparse point 一律算链接（Windows 上 junction 的 S_ISLNK 可能为假）。"""
    try:
        st = st or os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _real_within(path, root_real):
    try:
        rp = os.path.realpath(path)
        root_c, rp_c = os.path.normcase(root_real), os.path.normcase(rp)
        return os.path.commonpath([rp_c, root_c]) == root_c
    except (OSError, ValueError):
        return False


def safe_walk(root, *, max_files=None, max_bytes=None, max_depth=None, on_issue=None):
    """安全遍历 root，产出 (dirpath, dirnames, filenames)，语义类似 os.walk(followlinks=False)。

    - 链接（symlink/junction/reparse）绝不进入 dirnames/files，作为 issue('link', rel, ...) 上报；
    - 每个目录 realpath 校验仍在 root 之内，越界/自环上报 escape/cycle 并跳过；
    - 目录深度、文件数、文件字节总量有上限；超限上报 limit_* 并停止继续展开；
    - 只产出普通文件（FIFO/设备等上报 special 并跳过）。
    """
    max_files = SAFE_SCAN_MAX_FILES if max_files is None else int(max_files)
    max_bytes = SAFE_SCAN_MAX_BYTES if max_bytes is None else int(max_bytes)
    max_depth = SAFE_SCAN_MAX_DEPTH if max_depth is None else int(max_depth)
    def report(kind, rel, detail=""):
        if on_issue is not None:
            try:
                on_issue(kind, rel, detail)
            except Exception:
                pass
    root = os.path.abspath(root)
    try:
        rst = os.lstat(root)
    except OSError as ex:
        report("unreadable", ".", repr(ex)[:120]); return
    if is_link_like(root, rst):
        report("link", ".", "根目录本身是符号链接/目录联接：拒绝跟随"); return
    if not stat.S_ISDIR(rst.st_mode):
        report("unreadable", ".", "不是目录"); return
    root_real = os.path.realpath(root)
    files_seen = 0
    bytes_seen = 0
    limit_hit = False
    def _key(st):
        return (st.st_dev, st.st_ino) if st.st_ino else None
    stack = [(root, frozenset(), 0)]
    while stack and not limit_hit:
        d, ancestors, depth = stack.pop()
        rel_d = os.path.relpath(d, root).replace(os.sep, "/")
        if rel_d == ".":
            rel_d = ""
        if depth > max_depth:
            report("limit_depth", rel_d or ".", f"目录深度超过 {max_depth}：拒绝继续展开"); continue
        try:
            dst = os.lstat(d)
        except OSError as ex:
            report("unreadable", rel_d or ".", repr(ex)[:120]); continue
        if is_link_like(d, dst) or not stat.S_ISDIR(dst.st_mode):
            report("link", rel_d or ".", "不是真实目录：拒绝跟随"); continue
        if not _real_within(d, root_real):
            report("escape", rel_d or ".", "realpath 越出根目录：拒绝"); continue
        dkey = _key(dst)
        if dkey is not None and dkey in ancestors:
            report("cycle", rel_d or ".", "目录自环：拒绝"); continue
        try:
            with os.scandir(d) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as ex:
            report("unreadable", rel_d or ".", repr(ex)[:120]); continue
        dirnames, filenames = [], []
        for e in entries:
            p = os.path.join(d, e.name)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            try:
                est = e.stat(follow_symlinks=False)
            except OSError as ex:
                report("unreadable", rel, repr(ex)[:120]); continue
            if is_link_like(p, est):
                report("link", rel, "符号链接/目录联接：不跟随、不读取"); continue
            mode = est.st_mode
            if stat.S_ISDIR(mode):
                dirnames.append(e.name)
            elif stat.S_ISREG(mode):
                if files_seen + 1 > max_files:
                    report("limit_files", rel, f"文件数超过上限 {max_files}：停止遍历"); limit_hit = True; break
                if bytes_seen + est.st_size > max_bytes:
                    report("limit_bytes", rel, f"文件字节总量超过上限 {max_bytes}：停止遍历"); limit_hit = True; break
                files_seen += 1; bytes_seen += int(est.st_size)
                filenames.append(e.name)
            else:
                report("special", rel, "非常规文件：跳过")
        yield d, dirnames, filenames
        child_anc = ancestors | ({dkey} if dkey is not None else set())
        for name in reversed(dirnames):
            p = os.path.join(d, name)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            try:
                cst = os.lstat(p)
            except OSError as ex:
                report("unreadable", rel, repr(ex)[:120]); continue
            if is_link_like(p, cst):
                report("link", rel, "符号链接/目录联接：不跟随"); continue
            if not stat.S_ISDIR(cst.st_mode):
                report("unreadable", rel, "不是目录"); continue
            if not _real_within(p, root_real):
                report("escape", rel, "realpath 越出根目录：拒绝"); continue
            ckey = _key(cst)
            if ckey is not None and ckey in child_anc:
                report("cycle", rel, "目录自环：拒绝"); continue
            stack.append((p, child_anc, depth + 1))


def load_allow(extra_dir=None):
    base = json.load(open(ALLOW_PATH, encoding="utf-8")) if os.path.exists(ALLOW_PATH) else {}
    if extra_dir and os.path.lexists(os.path.join(extra_dir, "leak_allow.json")):
        raise SystemExit("不接受题库自带的 leak_allow.json。请独立复核后把逐题规则放入 runner 的 bench/leak_allow.json。")
    return base


def _is_env_where(where):
    return any(where.startswith(w) for w in ENV_WHERE)


def _is_path_where(where):
    return where == "path" or where.startswith("path:")


def hits(text, where, out, ctx=30, sha=None, soft_out=None):
    """扫一段文本，命中追加到 out（每条带 level：hard / soft）。

    - 硬拦截词：任何位置都记；
    - 软词：题面 / 工作目录文件内容 / 工作目录内相对路径里记（需要人工放行）；运行环境位置（工作目录绝对路径、
      环境变量、启动命令、覆盖层）只记到 soft_out（默认模块级 SOFT_NOTES）作提示，不进 out、不拦；
    - 路径里的软词只认完整的路径组件。"""
    text = text or ""
    for m in HARD_RX.finditer(text):
        a, b = max(0, m.start() - ctx), min(len(text), m.end() + ctx)
        out.append({"where": where, "term": m.group(0), "sha": sha, "level": "hard",
                    "context": text[a:b].replace("\n", "⏎")})
    rx = _COMPONENT_SOFT if _is_path_where(where) else SOFT_RX
    sink = (SOFT_NOTES if soft_out is None else soft_out) if _is_env_where(where) else out
    for m in rx.finditer(text):
        term = m.group(0).lstrip("\\/_.- \t")
        a, b = max(0, m.start() - ctx), min(len(text), m.end() + ctx)
        sink.append({"where": where, "term": term, "sha": sha, "level": "soft",
                     "context": text[a:b].replace("\n", "⏎")})
    if len(SOFT_NOTES) > 200:
        del SOFT_NOTES[:-200]


def _scan_issue(out, kind, rel, detail):
    term = {"link": "UNSAFE_LINK", "cycle": "UNSAFE_LINK", "escape": "UNSAFE_LINK"}.get(
        kind, "SCAN_LIMIT" if kind.startswith("limit") else "UNREADABLE")
    out.append({"where": f"scan:{rel}", "term": term, "context": f"{kind}: {detail}"[:160]})


def scan_dir(wdir, out, label_root=True, *, nodekit=None, max_files=None, max_bytes=None, max_file_bytes=None):
    """审计 RT-02：安全遍历并扫描目录（不跟随链接；链接/越界/自环/上限计入 out，绝不静默）。"""
    if label_root:
        hits(os.path.abspath(wdir), "path:<工作目录>", out)
    max_files = SAFE_SCAN_MAX_FILES if max_files is None else int(max_files)
    max_bytes = SAFE_SCAN_MAX_BYTES if max_bytes is None else int(max_bytes)
    max_file_bytes = SAFE_SCAN_MAX_FILE_BYTES if max_file_bytes is None else int(max_file_bytes)
    bytes_read = 0

    def on_issue(kind, rel, detail):
        # Only the fresh link installed by stage_workspace, never a name-only exemption.
        if kind == "link" and nodekit and rel == "node_modules":
            target = os.path.join(wdir, rel)
            try:
                if os.path.isdir(nodekit) and os.path.samefile(target, nodekit):
                    return
            except OSError:
                pass
        _scan_issue(out, kind, rel, detail)

    for root, dirs, files in safe_walk(wdir, max_files=max_files, max_bytes=max_bytes, on_issue=on_issue):
        for d in list(dirs):
            rel = os.path.relpath(os.path.join(root, d), wdir)
            if d == ".git":
                out.append({"where": "git", "term": ".git", "context": rel})
            if d == "node_modules":  # 预装的第三方库：只查名字，不查内容
                dirs.remove(d); continue
            hits(rel, "path", out)
        for f in files:
            full = os.path.join(root, f); rel = os.path.relpath(full, wdir); hits(rel, "path", out)
            # 每个结果再做一次 lstat/realpath 校验：扫描过程中被换成链接的目标一律拒绝读取
            if is_link_like(full) or not _real_within(full, os.path.realpath(wdir)):
                _scan_issue(out, "link", rel, "文件是链接或越出扫描根目录：拒绝读取"); continue
            ext = os.path.splitext(f)[1].lower()
            try:
                size = os.lstat(full).st_size
                if size > max_file_bytes:
                    _scan_issue(out, "limit_bytes", rel, f"单文件 {size} 字节超过上限 {max_file_bytes}"); continue
                if bytes_read + size > max_bytes:
                    _scan_issue(out, "limit_bytes", rel, f"扫描字节总量超过上限 {max_bytes}"); break
                if ext in (".xlsx", ".xlsm", ".docx", ".pptx"):
                    with zipfile.ZipFile(full) as z:
                        for n in z.namelist():
                            info = z.getinfo(n)
                            if info.file_size > max_file_bytes:
                                _scan_issue(out, "limit_bytes", rel + "!" + n, "压缩包成员过大：拒绝读取"); continue
                            if bytes_read + info.file_size > max_bytes:
                                _scan_issue(out, "limit_bytes", rel + "!" + n, "扫描字节总量超过上限"); break
                            if n.endswith((".xml", ".rels")):
                                data = z.read(n); bytes_read += len(data)
                                hits(data.decode("utf-8", "replace"), f"file:{rel}!{n}", out)
                elif ext in TEXT_EXT:
                    raw = open(full, "rb").read()
                    bytes_read += len(raw)
                    hits(raw.decode("utf-8", "replace"), "file:" + rel, out,
                         sha=hashlib.sha256(raw).hexdigest())
            except zipfile.BadZipFile:  # 扩展名是 docx/xlsx 但其实不是压缩包：按纯文本查
                raw = open(full, "rb").read(); bytes_read += len(raw)
                hits(raw.decode("utf-8", "replace"), f"file:{rel}", out)
            except Exception as ex:
                out.append({"where": f"file:{rel}", "term": "UNREADABLE", "context": repr(ex)[:120]})


def scan_env(env, out, soft_out=None):
    for k, v in env.items():
        hits(k, "env:name", out, soft_out=soft_out); hits(f"{k}={v}", f"env:{k}", out, soft_out=soft_out)


def filter_allowed(task_id, found, allow):
    """放行「人工确认过、且只对这一段原文成立」的命中。

    审计修正（P2-1）：原来一条 {"term": "*", "where": "file:context.txt"} 把 34 个长文文件里的
    *任何* 命中都放行，包括 answer key / hidden test / task_id —— 等于把这 1.7 MB 正文排除在自检
    之外；而且 r.get("context", "") in h["context"] 在没有 context 键时恒真。现在三条路：
      ① 显式词条：term 必须逐字等于命中词，给了 context 就必须真的出现在片段里；
      ② by_hash 豁免：只有「文件内容哈希与审定时一致」且「词也在当时那份名单里」才生效 ——
         长文被改动一个字，豁免立刻失效，改完必须重新审定；
      ③ 其余一律算命中。不再支持 term=*。
    """
    rules = allow.get(task_id, []) + allow.get("*", [])
    keep = []
    for h in found:
        term = (h.get("term") or "").lower()
        ok = False
        for r in rules:
            rt = (r.get("term") or "").lower()
            if rt in ("", "*"):
                continue  # 通配已停用：必须写明具体词
            if rt != term:
                continue
            if not h["where"].startswith(r.get("where", "")):
                continue
            ctx = r.get("context")
            if ctx and ctx not in h["context"]:
                continue
            ok = True
            break
        if not ok and h.get("sha"):
            for e in allow.get("by_hash", []):
                if e.get("sha256") != h["sha"]:
                    continue
                if term not in {(x or "").lower() for x in e.get("terms", [])}:
                    continue
                if not h["where"].startswith(e.get("where", "")):
                    continue
                ok = True
                break
        if not ok:
            keep.append(h)
    return keep


def check_task(tdir, allow=None):
    import external_suite, prompting
    allow = load_allow() if allow is None else allow
    t = external_suite.load_task_dir(tdir)
    if t is None:
        return []
    found = []
    hits(prompting.render(t), "prompt", found)
    followup = prompting.revision(t)
    if followup:
        hits(followup, "prompt:revision", found)
    wsrc = os.path.join(tdir, "inputs") if t.get("_layout") == "office_manifest" else os.path.join(tdir, "workspace")
    if os.path.isdir(wsrc):
        scan_dir(wsrc, found, label_root=False)
    return filter_allowed(t["task_id"], found, allow)


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--tasks", default=os.path.join(ROOT, "tasks"))
    ap.add_argument("--json", action="store_true", help="以 JSON 输出全部命中（用来写 leak_allow.json）")
    a = ap.parse_args(); allow = load_allow(a.tasks); bad = {}
    import external_suite
    for tid in sorted(os.listdir(a.tasks)):
        sub = os.path.join(a.tasks, tid)
        if os.path.isdir(sub) and (external_suite.is_standard_task_dir(sub) or external_suite.is_office_task_dir(sub)):
            h = check_task(sub, allow)
            if h:
                bad[tid] = h
    if a.json:
        print(json.dumps(bad, ensure_ascii=False, indent=1)); return 1 if bad else 0
    for tid, hs in bad.items():
        for h in hs[:5]:
            print(f"✘ {tid}  [{h['where']}]  “{h['term']}”  …{h['context']}…")
        if len(hs) > 5:
            print(f"  …另有 {len(hs) - 5} 处")
    print(f"\n扫描完成：{len(bad)} 道题有未放行的命中。" if bad else "\n扫描完成：没有发现测试元信息。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
