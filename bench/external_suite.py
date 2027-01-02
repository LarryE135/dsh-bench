#!/usr/bin/env python3
"""外部套件挂载适配器（v1.3）：支持通过 `--suite-dir` 加载并评测仓库外的独立测试集。

兼容两种目录结构：
  1. 标准 DSH-Bench 结构：`<dir>/<task_id>/task.json` + `<dir>/<task_id>/workspace/`；
  2. 公开题面 / 私有真值结构（直接兼容 dsh-flash-presets 的 benchmarks/office/base-v1 与 addendum-v1）：
     `<dir>/<task_id>/task_manifest.json` + `<dir>/<task_id>/任务说明.md`（或 `prompt.md`）+ `<dir>/<task_id>/inputs/`。

隔离原则：
  - 办公清单格式向被测 agent 的工作目录仅拷入 `inputs/`，并新建空目录 `deliverables/` 与 `scratch/`；
  - `task_manifest.json`、`input_manifest.json`、`任务目录.json` 与 `grading/` 绝不进入工作目录；
  - 私有真值路径（如 `$OFFICE_BENCH_PRIVATE`）仅在外部判分器进程内可见，被测 agent 的清洗环境绝不暴露。
"""
import collections
import hashlib
import json
import os
import shutil
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

PROMPT_CANDIDATES = ("任务说明.md", "prompt.md", "PROMPT.md", "instructions.md", "README.md")

# 这些字段只描述题目的角色/来源/展示，不影响判分；其余 task 字段（test_files、func_name、pass_q_min、
# answer_position、answer_sheet、ext、outputs、grader_version、timeout_s……）都进指纹（审计 G-F08）。
_FP_EXCLUDE = frozenset((
    "task_id", "role", "layer", "role_note", "source", "prompt", "prompt_raw", "title", "dimension",
    "cluster", "stratum", "batch", "license", "source_id", "version", "grader_cmd", "calibration_role",
))
_HIDDEN_CACHE = {}


def _hidden_digest(tdir, tid):
    """隐藏测试/真值内容摘要（审计 G-F08）：磁盘 hidden/ 优先，否则只读查 _answers.bin（不落盘）。"""
    h = hashlib.sha256()
    hid = os.path.join(tdir, "hidden")
    items = None
    if os.path.isdir(hid):
        items = {}
        for root, dirs, files in os.walk(hid):
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(root, d)))
            for f in sorted(files):
                fp = os.path.join(root, f)
                if os.path.islink(fp) or not os.path.isfile(fp):
                    continue
                rel = os.path.relpath(fp, hid).replace(os.sep, "/")
                try:
                    with open(fp, "rb") as fh:
                        items[rel] = fh.read()
                except OSError:
                    items[rel] = None
    else:
        try:
            import answers
            tasks_dir = os.path.dirname(os.path.abspath(tdir))
            pack = os.environ.get("DSHB_ANSWERS") or os.path.join(tasks_dir, answers.PACK)
            if os.path.isfile(pack):
                st = os.stat(pack)
                key = (os.path.abspath(pack), st.st_mtime_ns, st.st_size, tid)
                items = _HIDDEN_CACHE.get(key)
                if items is None:
                    items = answers.hidden_from_pack(tasks_dir, tid)
                    if items is not None:
                        _HIDDEN_CACHE.clear()
                        _HIDDEN_CACHE[key] = items
        except Exception:
            items = None
    if items is None:
        h.update(b"hidden:absent\x00")
    else:
        h.update(b"hidden:present\x00")
        for rel in sorted(items):
            h.update(rel.encode("utf-8"))
            h.update(b"\x00")
            data = items[rel]
            h.update(hashlib.sha256(data).hexdigest().encode("ascii") if data is not None else b"UNREADABLE")
            h.update(b"\n")
    return h.hexdigest()


def is_standard_task_dir(tdir):
    return os.path.isfile(os.path.join(tdir, "task.json"))


def is_office_task_dir(tdir):
    return os.path.isfile(os.path.join(tdir, "task_manifest.json")) and os.path.isdir(os.path.join(tdir, "inputs"))


def public_manifest_row(task):
    """从原始 task.json 生成公开索引。题面不重复导出，角色复核备注可能引用答案。"""
    row = {k: v for k, v in task.items() if k not in ("prompt", "revision_prompt", "role_note")}
    row.setdefault("batch", "base")
    return row


def _find_prompt(tdir):
    for name in PROMPT_CANDIDATES:
        p = os.path.join(tdir, name)
        if os.path.isfile(p):
            return p
    return None


def load_task_dir(tdir, suite_label=None, grader_cmd=None, *, include_calibration=False):
    """把单个题目目录读成标准 task 字典；无法识别返回 None。"""
    tdir = os.path.abspath(tdir)
    if is_standard_task_dir(tdir):
        t = json.load(open(os.path.join(tdir, "task.json"), encoding="utf-8"))
        # 原始角色只用于再次校准。不要把它交给判分器，也不要为此改动计入 grading_id 的判分器实现摘要。
        if not include_calibration:
            t.pop("calibration_role", None)
        t.setdefault("role", "main")
        t["_layout"] = "standard"
        t["_task_dir"] = tdir
        t["_orig_grader"] = t.get("grader")
        if grader_cmd and (t.get("grader") == "external_cmd" or not t.get("grader")):
            t["grader"] = "external_cmd"
            t.setdefault("grader_cmd", grader_cmd)
        return t

    if is_office_task_dir(tdir):
        mf = json.load(open(os.path.join(tdir, "task_manifest.json"), encoding="utf-8"))
        tid = str(mf.get("task_id") or os.path.basename(tdir))
        pf = _find_prompt(tdir)
        if pf is None:
            raise ValueError(f"{tid} 缺少任务说明文件（{'、'.join(PROMPT_CANDIDATES)}）")
        with open(pf, encoding="utf-8-sig") as f:
            prompt = f.read().strip()
        if not prompt:
            raise ValueError(f"{tid} 的任务说明为空（{os.path.basename(pf)}）")
        ver = str(mf.get("version") or "")
        # 审计 G-08：清单没写 pass_q_min 时按 100（满分才算通过）。以前默认 0，valid=true 且 Q=0 也判通过。
        threshold = mf.get("pass_q_min", 100)
        if isinstance(threshold, bool) or not 0 <= float(threshold) <= 100:
            raise ValueError(f"{tid}: pass_q_min must be between 0 and 100")
        effective_cmd = mf.get("grader_cmd") or grader_cmd or os.environ.get("DSHB_EXTERNAL_GRADER")
        grader_name = "external_cmd" if effective_cmd else "office_structural"
        label = suite_label or os.path.basename(os.path.dirname(tdir)) or "external"
        return {
            "task_id": tid,
            "role": str(mf.get("role") or "main"),
            "batch": str(mf.get("batch") or "external"),
            "dimension": str(mf.get("dimension") or "日常办公"),
            "source": f"external:{label}",
            "source_id": tid,
            "stratum": f"office-v{ver}" if ver else "office-ext",
            "cluster": str(mf.get("cluster") or tid),
            "grader": grader_name,
            "grader_cmd": effective_cmd,
            "grader_version": mf.get("grader_version"),
            "license": str(mf.get("license") or "external"),
            "timeout_s": int(mf.get("timeout_s") or 1200),
            "prompt": prompt,
            "prompt_raw": True,
            "pass_q_min": float(threshold),
            "outputs": mf.get("outputs") or {},
            "version": ver,
            "title": str(mf.get("title") or tid),
            "_layout": "office_manifest",
            "_task_dir": tdir,
        }
    return None


def load_tasks_from_dir(tasks_dir, split="all", grader_cmd=None):
    """遍历目录加载全部可识别题目（标准 task.json 与外部 office manifest 混合兼容）。"""
    tasks_dir = os.path.abspath(tasks_dir)
    if not os.path.isdir(tasks_dir):
        raise SystemExit(f"找不到题目目录：{tasks_dir}")
    label = os.path.basename(tasks_dir)
    out = []
    seen = {}
    for entry in sorted(os.listdir(tasks_dir)):
        sub = os.path.join(tasks_dir, entry)
        if not os.path.isdir(sub):
            continue
        t = load_task_dir(sub, suite_label=label, grader_cmd=grader_cmd)
        if t is None:
            continue
        tid = t.get("task_id")
        if not isinstance(tid, str) or not tid.strip():
            raise SystemExit(f"题目目录 {sub} 缺少有效的 task_id")
        if tid in seen:
            raise SystemExit(f"题号重复：{tid}（{seen[tid]} 和 {sub}）")
        seen[tid] = sub
        role = t.get("role", "main")
        if split == "all" or (split == "pool" and role in ("main", "reserve")) or role == split:
            out.append(t)
    return out


def task_fingerprint(task, tdir=None, *, legacy_grader=None, public=False):
    """计算单题内容指纹（题面 + 判分器 + 全部输入文件），防止跨外部套件或改题后错误复用旧作答。"""
    tdir = os.path.abspath(tdir or (task.get("_task_dir") if isinstance(task, dict) else ""))
    h = hashlib.sha256()
    tid = str(task.get("task_id") or os.path.basename(tdir))
    layout = task.get("_layout") if isinstance(task, dict) else None
    is_office = layout == "office_manifest" or (
        not os.path.isdir(os.path.join(tdir, "workspace")) and os.path.isdir(os.path.join(tdir, "inputs"))
    )
    h.update(tid.encode("utf-8"))
    h.update(b"\0")
    # 办公清单题在作答/重评间切换内置结构校验与外部私有判分器（--grader-cmd）不改变题面本身，指纹需保持稳定
    grader_id = "office_manifest" if is_office else str(task.get("_orig_grader", task.get("grader")) or "")
    h.update((legacy_grader or grader_id).encode("utf-8"))
    h.update(b"\0")
    try:
        import prompting
        prompt_text = prompting.render(task)
    except Exception:
        prompt_text = str(task.get("prompt") or "")
    h.update(prompt_text.encode("utf-8", "replace"))
    h.update(b"\0")
    if "revision_prompt" in task:
        h.update(b"second-turn-v1\0")
        h.update(prompting.revision(task).encode("utf-8"))
        h.update(b"\0")
    # 审计 G-F08：判分相关字段 + hidden/ 真值内容都进指纹；改隐藏测试/金标准/判分规则后 task_sha 一定变化。
    fields = {}
    if isinstance(task, dict):
        for k, v in task.items():
            if k.startswith("_") or k in _FP_EXCLUDE:
                continue
            if is_office and k == "grader":
                continue  # 办公清单题在结构兜底与外部判分器间切换不改变题面指纹
            fields[k] = v
    h.update(b"grading-fields\x00")
    h.update(json.dumps(fields, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8"))
    h.update(b"\x00")
    h.update(b"hidden\x00")
    # 分包传输先比对无答案包时的公开指纹。判分时仍使用包含真值的原始指纹。
    hidden = hashlib.sha256(b"hidden:absent\x00").hexdigest() if public else _hidden_digest(tdir, tid)
    h.update(hidden.encode("ascii"))
    h.update(b"\x00")
    if is_office:
        in_dir = os.path.join(tdir, "inputs")
        h.update(b"office_manifest\0")
        outputs = task.get("outputs")
        if outputs:
            h.update(json.dumps(outputs, sort_keys=True, ensure_ascii=False).encode("utf-8"))
            h.update(b"\0")
    else:
        in_dir = os.path.join(tdir, "workspace")
        h.update(b"standard\0")
    if os.path.isdir(in_dir):
        entries = []
        for root, dirs, files in os.walk(in_dir):
            dirs[:] = sorted(d for d in dirs if d not in ("node_modules", ".git", "__pycache__"))
            for f in sorted(files):
                fp = os.path.join(root, f)
                rel = os.path.relpath(fp, in_dir).replace(os.sep, "/")
                entries.append((rel, fp))
        entries.sort(key=lambda x: x[0])
        for rel, fp in entries:
            h.update(rel.encode("utf-8"))
            h.update(b"\0")
            try:
                fh = hashlib.sha256()
                with open(fp, "rb") as rf:
                    while True:
                        chunk = rf.read(65536)
                        if not chunk:
                            break
                        fh.update(chunk)
                h.update(fh.hexdigest().encode("ascii"))
            except OSError:
                h.update(b"UNREADABLE")
            h.update(b"\n")
        # 空目录也会被 stage_workspace 复制进作答环境（例如空的 inbox/ 会影响“目录是否存在”类题目）。
        # 非空目录的存在已由其中文件相对路径体现；只补哈希空叶目录，避免改变无空目录题目的指纹。
        empty_dirs = []
        for root, dirs, files in os.walk(in_dir):
            dirs[:] = sorted(d for d in dirs if d not in ("node_modules", ".git", "__pycache__"))
            for d in dirs:
                dp = os.path.join(root, d)
                try:
                    if not os.listdir(dp):
                        empty_dirs.append(os.path.relpath(dp, in_dir).replace(os.sep, "/"))
                except OSError:
                    pass
        for rel in sorted(empty_dirs):
            h.update(b"empty-dir\x00" + rel.encode("utf-8") + b"\x00")
    return h.hexdigest()[:16]


def grading_fingerprints(task, tdir):
    canonical = task_fingerprint(task, tdir)
    hashes = {canonical}
    if task.get("_layout") == "office_manifest":
        # Older runners hashed the effective grader alongside the same task content.
        for grader in ("office_structural", "external_cmd"):
            hashes.add(task_fingerprint(task, tdir, legacy_grader=grader))
    return canonical, hashes


def stage_workspace(task, tdir, wdir):
    """按题目布局准备被测 agent 的干净工作目录。

    - 标准题：复制 `<tdir>/workspace/` → `<wdir>`；
    - 办公清单题：只复制 `<tdir>/inputs/` → `<wdir>/inputs/`，并新建空 `deliverables/`、`scratch/`，
      绝不拷入 `task_manifest.json` / `input_manifest.json`（同时满足防泄题与 leakcheck）。
    """
    layout = task.get("_layout") if isinstance(task, dict) else None
    if layout == "office_manifest" or (
        not os.path.isdir(os.path.join(tdir, "workspace")) and os.path.isdir(os.path.join(tdir, "inputs"))
    ):
        os.makedirs(wdir, exist_ok=True)
        shutil.copytree(os.path.join(tdir, "inputs"), os.path.join(wdir, "inputs"))
        os.makedirs(os.path.join(wdir, "deliverables"), exist_ok=True)
        os.makedirs(os.path.join(wdir, "scratch"), exist_ok=True)
        return wdir
    shutil.copytree(os.path.join(tdir, "workspace"), wdir)
    return wdir


def summarize_dir(tasks_dir, grader_cmd=None):
    """返回外部套件目录的概览字典（题数、布局、维度、指纹）。"""
    tasks = load_tasks_from_dir(tasks_dir, split="all", grader_cmd=grader_cmd)
    dims = collections.Counter(t.get("dimension", "?") for t in tasks)
    layouts = collections.Counter(t.get("_layout", "?") for t in tasks)
    graders = collections.Counter(t.get("grader", "?") for t in tasks)
    h = hashlib.sha256()
    for t in sorted(tasks, key=lambda x: x["task_id"]):
        h.update(t["task_id"].encode("utf-8"))
        h.update(b":")
        tdir = t["_task_dir"]
        meta_p = os.path.join(tdir, "task.json") if t["_layout"] == "standard" else os.path.join(tdir, "task_manifest.json")
        if os.path.isfile(meta_p):
            h.update(hashlib.sha256(open(meta_p, "rb").read()).hexdigest().encode("ascii"))
        h.update(b"\n")
    return {
        "dir": os.path.abspath(tasks_dir),
        "name": os.path.basename(os.path.abspath(tasks_dir)),
        "n_tasks": len(tasks),
        "task_ids": [t["task_id"] for t in tasks],
        "dims": dict(dims),
        "layouts": dict(layouts),
        "graders": dict(graders),
        "sha": h.hexdigest()[:16],
    }


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("用法: python bench/external_suite.py <external_suite_dir>")
        sys.exit(2)
    info = summarize_dir(sys.argv[1])
    print(json.dumps(info, ensure_ascii=False, indent=2))
