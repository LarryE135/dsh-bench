#!/usr/bin/env python3
"""题目包自检：manifest、tasks/ 目录、答案桶三者是否一致。不联网、不跑模型。

检查项（任一不符即 exit 1）：
  1. manifest.csv / manifest.jsonl / tasks/ 三方的 task_id 集合完全相同；
  2. 每道题都有 task.json，且必备字段齐全（task_id/dimension/source/source_id/license/role/grader/timeout_s/prompt）；
  3. task.json 的 task_id 与目录名一致，全部公开字段与 manifest.jsonl 一致；
  4. task.json 里 grader 需要的附加字段存在（见 REQUIRED_BY_GRADER）；
5. 答案桶 tasks/_answers.bin 覆盖所有带 hidden/ 的题（用 answers.unpack 前的只读检查）；
6. manifest/workspace_files.json 与实际 workspace/ 文件清单一致。
  7. xlsx 脱敏门禁（审计 C-F03）：workspace 与答案桶内所有 xlsx/xlsm 的 docProps 不得残留真名/公司，
     xl/workbook.xml 不得含 x15ac:absPath，externalLinks 目标不得是本机/云端绝对路径，
     也不得出现出题人本机路径痕迹（如 /Users/、C:\\Users\\、Desktop、test_data_leakage）。

用法：python bench/check_tasks.py [--root .]
"""
import argparse, hashlib, io, zipfile
import collections
import json
import os
import sys
import re

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

BASE_FIELDS = ["task_id", "dimension", "source", "source_id", "license", "role", "grader", "timeout_s", "prompt"]
REQUIRED_BY_GRADER = {
    "lcb_functional": ["func_name"],
    "polyglot_python": ["test_files"],
    "polyglot_javascript": ["test_files"],
    "repo_python": ["test_files"],
    "ssb_cells": ["answer_sheet", "answer_position"],
}


def known_graders():
    """判分器名单不在这里手写：直接读 bench/grade.py 的 GRADERS 字典键，避免两边漂移。"""
    src = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "grade.py"), encoding="utf-8").read()
    block = src.split("GRADERS = {", 1)[1].split("}", 1)[0]
    return set(re.findall(r'"([a-z0-9_]+)"\s*:', block))


def load_csv(path):
    import csv
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _manifest_differences(task, row):
    """核对公开字段及类型，只报告字段名，避免输出题面和角色备注。"""
    from external_suite import public_manifest_row
    expected = public_manifest_row(task)
    actual = public_manifest_row(row)
    # 旧索引可能省略默认批次或原样带有题面。其余被生成器排除的字段不可进入公开索引。
    extra = row.keys() - actual.keys()
    if row.get("prompt") == task.get("prompt"):
        extra.discard("prompt")
    changed = {key for key in expected.keys() & actual.keys()
               if json.dumps(expected[key], sort_keys=True) != json.dumps(actual[key], sort_keys=True)}
    return sorted((expected.keys() ^ actual.keys()) | extra | changed)


def answer_bucket(tasks_dir):
    """核验仓库本地 tasks/_answers.bin，不因 DSHB_ANSWERS 指向外部副本而掩盖本地答案桶问题。"""
    import answers
    z = answers._load(tasks_dir, use_env=False)
    if z is None:
        return None
    return collections.Counter(n.split("/", 1)[0] for n in z.namelist() if "/" in n)


PLACEHOLDER = "Anonymous"
_PATH_TRACE = re.compile(r"[A-Za-z]:\\|/Users/|/home/|d\.docs\.live\.net|test_data_leakage|"
                         r"Temporary%20Directory|Temporary Directory|DOCUME~|LOCALS~|Desktop|AppData|OneDrive")
_FIELDS = (("dc:creator", (PLACEHOLDER,)), ("cp:lastModifiedBy", (PLACEHOLDER,)))
_APP_FIELDS = (("Company", ("", PLACEHOLDER)), ("Manager", ("", PLACEHOLDER)))


def _xml_tag_values(txt, tag):
    return [m.group(1).strip() for m in re.finditer(r"<" + tag + r"(?:\s[^>]*)?>([^<]*)</" + tag + r">", txt)]


def _scan_xlsx_hygiene(label, raw, problems):
    """检查一个 xlsx 的元数据/路径残留；problems 里追加可读诊断。返回 1 表示检查了一个文件。"""
    try:
        z = zipfile.ZipFile(io.BytesIO(raw))
    except Exception as e:
        problems.append("%s：xlsx 不是合法 zip（%s）" % (label, str(e)[:60]))
        return 1
    names = set(z.namelist())
    def read_xml(n):
        try:
            return z.read(n).decode("utf-8", "replace")
        except Exception:
            return ""
    if "docProps/core.xml" in names:
        txt = read_xml("docProps/core.xml")
        for tag, ok in _FIELDS:
            for v in _xml_tag_values(txt, tag):
                if v and v not in ok:
                    problems.append("%s：xlsx 元数据残留 %s=%r（应为 Anonymous）" % (label, tag, v[:40]))
        if _PATH_TRACE.search(txt):
            problems.append("%s：docProps/core.xml 含本机路径痕迹" % label)
    if "docProps/app.xml" in names:
        txt = read_xml("docProps/app.xml")
        for tag, ok in _APP_FIELDS:
            for v in _xml_tag_values(txt, tag):
                if v not in ok:
                    problems.append("%s：xlsx 元数据残留 %s=%r（应为空或 Anonymous）" % (label, tag, v[:40]))
        if _PATH_TRACE.search(txt):
            problems.append("%s：docProps/app.xml 含本机路径痕迹" % label)
    if "docProps/custom.xml" in names:
        txt = read_xml("docProps/custom.xml")
        if _PATH_TRACE.search(txt):
            problems.append("%s：docProps/custom.xml 含本机路径痕迹" % label)
    if "xl/workbook.xml" in names:
        txt = read_xml("xl/workbook.xml")
        if "absPath" in txt:
            problems.append("%s：xl/workbook.xml 仍含 x15ac:absPath 本机路径" % label)
        if _PATH_TRACE.search(txt):
            problems.append("%s：xl/workbook.xml 含本机路径痕迹（如 definedName 里的盘符路径）" % label)
    for n in sorted(names):
        if n.startswith("xl/externalLinks/_rels/") and n.endswith(".rels"):
            txt = read_xml(n)
            for m in re.finditer(r'Target="([^"]*)"', txt):
                t = m.group(1)
                if any(ch in t for ch in "/\\:") or t.lower().startswith("http"):
                    problems.append("%s：%s 外链目标仍是本机/云端路径" % (label, n))
                    break
        if (n.startswith("xl/comments") and n.endswith(".xml")):
            txt = read_xml(n)
            for v in _xml_tag_values(txt, "author"):
                if v and v != PLACEHOLDER:
                    problems.append("%s：%s 批注作者未脱敏" % (label, n))
                    break
    return 1


def check_xlsx_hygiene(tasks_dir, dir_ids, problems):
    """审计 C-F03 回归门禁：workspace 明文 xlsx + 答案桶内所有 xlsx（含 hidden/golden.xlsx）。"""
    n = 0
    for tid in dir_ids:
        for sub in ("workspace", "hidden"):
            base = os.path.join(tasks_dir, tid, sub)
            if not os.path.isdir(base):
                continue
            for r, _, fs in os.walk(base):
                for f in fs:
                    if f.lower().endswith((".xlsx", ".xlsm")):
                        p = os.path.join(r, f)
                        rel = "tasks/" + os.path.relpath(p, tasks_dir).replace(os.sep, "/")
                        try:
                            raw = open(p, "rb").read()
                        except OSError as ex:
                            problems.append("%s：读不出来（%s）" % (rel, ex))
                            continue
                        n += _scan_xlsx_hygiene(rel, raw, problems)
    try:
        import answers
        z = answers._load(tasks_dir, use_env=False)
    except Exception:
        z = None
    if z is not None:
        for info in z.infolist():
            if info.filename.lower().endswith((".xlsx", ".xlsm")):
                n += _scan_xlsx_hygiene("答案桶:" + info.filename, z.read(info), problems)
    return n


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    a = ap.parse_args()
    root = os.path.abspath(a.root)
    tasks_dir = os.path.join(root, "tasks")
    man_csv = os.path.join(root, "manifest", "manifest.csv")
    man_jsonl = os.path.join(root, "manifest", "manifest.jsonl")
    ws_files = os.path.join(root, "manifest", "workspace_files.json")

    problems = []
    notes = []
    KNOWN_GRADERS = known_graders()

    csv_rows = load_csv(man_csv)
    csv_ids = [r["task_id"] for r in csv_rows]
    jsonl_ids = []
    jrow = {}
    with open(man_jsonl, encoding="utf-8") as f:
        for lineno, line in enumerate(f, 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
                if not isinstance(entry, dict) or not isinstance(entry.get("task_id"), str):
                    raise ValueError
            except ValueError:
                problems.append(f"manifest.jsonl 第 {lineno} 行无效")
                continue
            tid = entry["task_id"]
            jsonl_ids.append(tid)
            jrow[tid] = entry
    all_dir_ids = sorted(d for d in os.listdir(tasks_dir)
                         if os.path.isdir(os.path.join(tasks_dir, d)) and not d.startswith("_"))

    up = os.path.join(root, "manifest", "upstream.json")
    up_spec = json.load(open(up, encoding="utf-8")) if os.path.exists(up) else None
    up_by_id = {x["task_id"]: x for x in (up_spec.get("tasks", []) if up_spec else [])}
    local_fetched = sorted(set(up_by_id) & set(all_dir_ids))
    # 本地按 upstream.json 抓回的受限题（.gitignore 已排除）不应影响随包题目的三方一致校验，单独验哈希
    dir_ids = [tid for tid in all_dir_ids if tid not in up_by_id or tid in set(csv_ids)]

    if collections.Counter(csv_ids) != collections.Counter(jsonl_ids):
        problems.append("manifest.csv 与 manifest.jsonl 的 task_id 集合不同：仅 csv 有 %s；仅 jsonl 有 %s"
                        % (sorted(set(csv_ids) - set(jsonl_ids)), sorted(set(jsonl_ids) - set(csv_ids))))
    if collections.Counter(csv_ids) != collections.Counter(dir_ids):
        problems.append("manifest 与 tasks/ 目录不匹配：仅 manifest 有 %s；仅目录有 %s"
                        % (sorted(set(csv_ids) - set(dir_ids)), sorted(set(dir_ids) - set(csv_ids))))
    dup = [k for k, v in collections.Counter(csv_ids).items() if v > 1]
    if dup:
        problems.append("manifest.csv 里 task_id 重复：" + ", ".join(sorted(dup)))

    by_id = {r["task_id"]: r for r in csv_rows}
    for tid in dir_ids:
        tdir = os.path.join(tasks_dir, tid)
        tj = os.path.join(tdir, "task.json")
        if not os.path.isfile(tj):
            problems.append(tid + "：缺 task.json")
            continue
        try:
            task = json.load(open(tj, encoding="utf-8"))
        except Exception as e:
            problems.append(tid + "：task.json 解析失败（%s）" % e)
            continue
        for f in BASE_FIELDS:
            if f not in task or task[f] in ("", None):
                problems.append("%s：task.json 缺字段 %s" % (tid, f))
        if task.get("task_id") != tid:
            problems.append("%s：task.json 的 task_id=%r 与目录名不一致" % (tid, task.get("task_id")))
        row = by_id.get(tid)
        if row:
            for f in ("license", "source", "grader", "role", "dimension"):
                if str(task.get(f, "")) != str(row.get(f, "")):
                    problems.append("%s：%s 不一致（task.json=%r / manifest.csv=%r）"
                                    % (tid, f, task.get(f), row.get(f)))
        jr = jrow.get(tid)
        if jr:
            differences = _manifest_differences(task, jr)
            if differences:
                problems.append(f"{tid}：manifest.jsonl 与 task.json 的公开字段不一致（{'、'.join(differences)}）")
        g = task.get("grader")
        if g not in KNOWN_GRADERS:
            problems.append("%s：未知 grader %r（bench/grade.py 的 GRADERS 里没有）" % (tid, g))
        else:
            for f in REQUIRED_BY_GRADER.get(g, []):
                if f not in task:
                    problems.append("%s：grader=%s 需要字段 %s" % (tid, g, f))
        if not os.path.isdir(os.path.join(tdir, "workspace")):
            notes.append(tid + "：没有 workspace/（纯问答题可以没有，其它题型请确认）")
        elif g == "polyglot_javascript" and os.path.lexists(os.path.join(tdir, "workspace", "node_modules")):
            problems.append("%s：JS 题 workspace 不得预置 node_modules（env 模式需挂载只读测试工具包）" % tid)

    if os.environ.get("DSHB_ANSWERS"):
        notes.append("已忽略 DSHB_ANSWERS 环境变量，直接核对本地 tasks/_answers.bin")
    bucket = answer_bucket(tasks_dir)
    if bucket is None:
        problems.append("缺 tasks/_answers.bin（判分读不到答案与隐藏测试）")
    else:
        hidden_missing = [tid for tid in all_dir_ids
                          if not os.path.isdir(os.path.join(tasks_dir, tid, "hidden")) and tid not in bucket]
        if hidden_missing:
            problems.append("这些题既没有明文 hidden/、答案桶里也没有：%s" % ", ".join(sorted(hidden_missing)[:12]))
        extra = [tid for tid in bucket if tid not in set(all_dir_ids)]
        if extra:
            problems.append("答案桶里有题号但 tasks/ 里没有：%s" % ", ".join(sorted(extra)[:12]))

    if os.path.isfile(ws_files):
        declared = json.load(open(ws_files, encoding="utf-8"))
        actual = {}  # tid -> {相对路径: sha256 前 16 位}
        for tid in dir_ids:
            wdir = os.path.join(tasks_dir, tid, "workspace")
            files = {}
            for r, _, fs in os.walk(wdir):
                for f in fs:
                    fp = os.path.join(r, f)
                    rel = os.path.relpath(fp, wdir).replace(os.sep, "/")
                    try:
                        files[rel] = hashlib.sha256(open(fp, "rb").read()).hexdigest()[:16]
                    except OSError as ex:
                        problems.append("%s：workspace 文件读不出来 %s（%s）" % (tid, rel, ex))
            actual[tid] = files
        if isinstance(declared, dict):
            for tid in sorted(set(actual) - set(declared)):
                problems.append("workspace_files.json 缺少题目：" + tid)
            for tid, files in declared.items():
                if tid not in actual:
                    problems.append("workspace_files.json 里有不存在的题：" + tid)
                else:
                    decl = dict(files) if isinstance(files, dict) else {k: None for k in files}
                    cur = actual[tid]
                    only_d = sorted(set(decl) - set(cur))
                    only_a = sorted(set(cur) - set(decl))
                    if only_d or only_a:
                        problems.append("%s：workspace 清单不一致（清单多 %s / 实际多 %s）"
                                        % (tid, only_d[:5], only_a[:5]))
                    else:
                        dirty = [k for k, v in decl.items() if v and cur.get(k) != v]  # 只比名字查不出改内容
                        if dirty:
                            problems.append("%s：workspace 文件内容被改过（哈希不符）：%s"
                                            % (tid, ", ".join(sorted(dirty)[:5])))
    else:
        notes.append("没有 manifest/workspace_files.json（跳过清单核对）")

    if up_spec is not None:
        ext = [x["task_id"] for x in up_spec.get("tasks", [])]
        for item in up_spec.get("tasks", []):
            if not item.get("answer_json_sha256"):
                problems.append("%s：upstream.json 缺少必填字段 answer_json_sha256" % item.get("task_id", "<unknown>"))
        if local_fetched:
            import answers as _answers
            for tid in local_fetched:
                tj = os.path.join(tasks_dir, tid, "task.json")
                want_h = up_by_id[tid].get("task_json_sha256")
                if not os.path.isfile(tj):
                    problems.append("%s：本地抓回目录缺 task.json" % tid)
                elif want_h:
                    got_h = hashlib.sha256(open(tj, "rb").read()).hexdigest()
                    if got_h != want_h:
                        problems.append("%s：本地抓回的 task.json 哈希与 upstream.json 不符" % tid)
                want_ans = up_by_id[tid].get("answer_json_sha256")
                if want_ans:
                    ans_plain = os.path.join(tasks_dir, tid, "hidden", "answer.json")
                    found_ans = False
                    if os.path.isfile(ans_plain):
                        found_ans = True
                        got_ans = hashlib.sha256(open(ans_plain, "rb").read()).hexdigest()
                        if got_ans != want_ans:
                            problems.append("%s：本地抓回的 hidden/answer.json 哈希与 upstream.json 不符" % tid)
                    pack_hidden = _answers.hidden_from_pack(tasks_dir, tid, use_env=False)
                    if pack_hidden and "answer.json" in pack_hidden:
                        found_ans = True
                        got_pack = hashlib.sha256(pack_hidden["answer.json"]).hexdigest()
                        if got_pack != want_ans:
                            problems.append("%s：答案桶内的 %s/answer.json 哈希与 upstream.json 不符" % (tid, tid))
                    if not found_ans:
                        problems.append("%s：本地抓回目录和答案桶均缺 hidden/answer.json" % tid)
            # 本地抓回来跑是允许的（.gitignore 里已按题号前缀排除），但不能被提交
            notes.append("有 %d 道受限题已被本地抓回（%s…）：题面与答案哈希已核对，.gitignore 已排除，别提交"
                         % (len(local_fetched), local_fetched[0]))
        miss = sorted({x.get("provider") for x in up_spec.get("tasks", [])} - set(up_spec.get("providers") or {}))
        if miss:
            problems.append("upstream.json 里有题引用了未记录的 provider：%s" % ", ".join(map(str, miss)))
        notes.append("按上游许可只披露、不发布：%d 道（python bench/fetch_data.py --provider <名字> 可本地抓回）" % len(ext))
    sdir = os.path.join(root, "suites")
    if os.path.isdir(sdir):
        import suites as _suites
        for row in _suites.summarize_suites(root):
            if row["missing"]:
                problems.append("套件 %s 引用了不存在的题：%s" % (row["name"], ", ".join(row["missing"][:5])))
            if row["n_tasks"] == 0:
                problems.append("套件 %s 为空" % row["name"])
    print("题目包自检：%d 个任务目录 / manifest.csv %d 行 / manifest.jsonl %d 行 / %d 种判分器"
          % (len(dir_ids), len(csv_ids), len(jsonl_ids), len(KNOWN_GRADERS)))
    print("答案桶：%s" % ("%d 题" % len(bucket) if bucket else "缺失"))
    xlsx_n = check_xlsx_hygiene(tasks_dir, dir_ids, problems)
    print("xlsx 脱敏门禁：检查 %d 个 xlsx/xlsm（workspace + 答案桶内 golden）" % xlsx_n)
    for n in notes:
        print("  提示：" + n)
    if problems:
        print("")
        print("✖ %d 处不一致：" % len(problems))
        for p in problems:
            print("  - " + p)
        return 1
    print("✓ 三方一致：manifest.csv / manifest.jsonl / tasks/ / _answers.bin")
    return 0


if __name__ == "__main__":
    sys.exit(main())
