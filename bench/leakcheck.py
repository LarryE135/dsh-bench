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
import argparse, hashlib, json, os, re, sys, zipfile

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


def load_allow(extra_dir=None):
    base = json.load(open(ALLOW_PATH, encoding="utf-8")) if os.path.exists(ALLOW_PATH) else {}
    if extra_dir:
        ep = os.path.join(extra_dir, "leak_allow.json")
        if os.path.isfile(ep):
            extra = json.load(open(ep, encoding="utf-8"))
            merged = dict(base)
            for k, v in extra.items():
                if isinstance(v, list) and isinstance(merged.get(k), list):
                    merged[k] = merged[k] + v
                else:
                    merged[k] = v
            return merged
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


def scan_dir(wdir, out, label_root=True):
    if label_root:
        hits(os.path.abspath(wdir), "path:<工作目录>", out)
    for root, dirs, files in os.walk(wdir):
        if os.path.islink(root):
            continue
        for d in list(dirs):
            rel = os.path.relpath(os.path.join(root, d), wdir)
            if d == ".git":
                out.append({"where": "git", "term": ".git", "context": rel})
            if d == "node_modules":  # 预装的第三方库：只查名字，不查内容
                dirs.remove(d); continue
            hits(rel, "path", out)
        for f in files:
            full = os.path.join(root, f); rel = os.path.relpath(full, wdir); hits(rel, "path", out)
            ext = os.path.splitext(f)[1].lower()
            try:
                if ext in (".xlsx", ".xlsm", ".docx", ".pptx"):
                    with zipfile.ZipFile(full) as z:
                        for n in z.namelist():
                            if n.endswith((".xml", ".rels")):
                                hits(z.read(n).decode("utf-8", "replace"), f"file:{rel}!{n}", out)
                elif ext in TEXT_EXT and os.path.getsize(full) < 50_000_000:
                    raw = open(full, "rb").read()
                    hits(raw.decode("utf-8", "replace"), "file:" + rel, out,
                         sha=hashlib.sha256(raw).hexdigest())
            except zipfile.BadZipFile:  # 扩展名是 docx/xlsx 但其实不是压缩包：按纯文本查
                hits(open(full, "rb").read().decode("utf-8", "replace"), f"file:{rel}", out)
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
