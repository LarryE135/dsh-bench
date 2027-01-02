#!/usr/bin/env python3
"""交卷与离线评分。跨机器只传公开指纹、必要运行指标和指定的最终交付物。"""
import sys

# Do not let an unlisted bench/*.py shadow a stdlib module before checking the kit.
if __name__ == "__main__" and not (sys.flags.isolated or getattr(sys.flags, "safe_path", False)):
    sys.path.pop(0)

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SUITES = ("agent-mini", "agent-focus", "agent-v7")
SCHEMA = "dsh-submission-1"
QUALITY_FIELDS = frozenset(("unverified", "resampled"))
MAX_FILE, MAX_TOTAL = 16 << 20, 128 << 20


def sha(data):
    return hashlib.sha256(data).hexdigest()


def filenames(task):
    if task.get("revision_prompt"):
        return ("delivery.json",)
    if task["grader"] == "repo_python":
        import handoff
        return handoff.project_files(task)
    return ({"lcb_stdio": "solution.py", "ssb_cells": "output.xlsx",
             "self_json_strict": "result.json"}[task["grader"]],)


def delivery_digest(task, rid, payloads):
    """Keep single-file hashes unchanged. Bind a project to both member names and contents."""
    paths = filenames(task)
    hashes = {name: sha(payloads[f"{rid}/{name}"]) for name in paths if f"{rid}/{name}" in payloads}
    if not hashes:
        return None
    require(len(hashes) == len(paths), f"{task['task_id']} 交付物缺失或摘要不符")
    if len(paths) == 1:
        return hashes[paths[0]]
    return sha(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode())


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def roster_ids(rosters, *, legacy=False):
    """Check the selected task set at both build time and kit startup."""
    mini, focus = rosters["agent-mini"], rosters["agent-focus"]
    challenge = [] if legacy else rosters["agent-v7"]
    require(all(isinstance(ids, list) for ids in (mini, focus, challenge)), "精简题单格式无效")
    ids = focus + challenge
    require(all(isinstance(tid, str) and re.fullmatch("[a-z0-9-]+", tid) for tid in ids), "无效题号")
    require(len(focus) == 8 and focus[:4] == mini and len(set(ids)) == len(ids)
            and (legacy or len(challenge) == 4), "精简题单规模或嵌套关系不符")
    return ids


def _ordinary(path):
    st = path.lstat()
    require(not (getattr(st, "st_file_attributes", 0) & 0x400 or stat.S_ISLNK(st.st_mode)), f"发现链接 {path}")
    if stat.S_ISDIR(st.st_mode):
        return False
    require(stat.S_ISREG(st.st_mode) and st.st_nlink == 1, f"发现非常规文件或硬链接 {path}")
    return True


def verify(role=None, *, runtime=False):
    """Check an exact distribution. Mutable runner data is separate from the immutable release."""
    manifest = ROOT / "distribution.json"
    require(_ordinary(manifest), "缺少发行清单")
    raw = manifest.read_bytes()
    info = json.loads(raw, object_pairs_hook=unique)
    require(info["role"] in ("test", "grader") and role in (None, info["role"]), "请使用对应角色的独立包")
    testing = info["role"] == "test"
    if testing:
        info["test_id"] = sha(raw)
    require(not os.environ.get("DSHB_ANSWERS") and not os.environ.get("DSHB_KEY"), "分包不能指定外部答案")
    files = info["files"]
    require(isinstance(files, dict) and "bench/exchange.py" in files, "发行清单无效")
    dirs = {parent.as_posix() for name in files for parent in Path(name).parents}
    seen = set()
    todo = [ROOT]
    while todo:
        for path in todo.pop().iterdir():
            name = path.relative_to(ROOT).as_posix()
            regular = _ordinary(path)
            if name == "distribution.json":
                continue
            if runtime and testing:
                if name == "config.json" and regular:
                    continue
                if name in ("runs", "runs_pre") and not regular:
                    continue  # non-importable experiment data, not part of the distribution
            if not regular:
                require(name in dirs, f"发现额外目录 {name}")
                todo.append(path)
                continue
            require(name in files, f"发现额外文件 {name}")
            if testing:
                require(path.name.lower() not in {"grade.py", "grade_runs.py", "answers.py", "_answers.bin",
                                                  "answer.json", "expected.json", "golden.xlsx", "tests.json"}
                        and not {"hidden", "reference"}.intersection(name.lower().split("/")),
                        f"测试目录混入评分文件 {name}")
            require(sha(path.read_bytes()) == files[name], f"发行文件校验失败 {name}")
            seen.add(name)
    require(seen == set(files), f"发行文件缺失或路径无效 {sorted(set(files) - seen)[:3]}")
    # A stale packer can omit a whole suite from both the ZIP and its file list.
    required = {f"suites/{suite}.json" for suite in SUITES} | {"prompts/code_repo.md"}
    require(required <= seen, f"分机包缺少必要文件 {sorted(required - seen)}，请用对应版本的打包工具重新构建")
    rosters = {suite: json.loads((ROOT / "suites" / f"{suite}.json").read_bytes())["task_ids"]
               for suite in SUITES}
    expected = {f"tasks/{tid}/task.json" for tid in roster_ids(rosters)}
    require(expected == {p for p in seen if p.startswith("tasks/") and p.endswith("/task.json")},
            "分机包题目与题单不符")
    # In v7 every starter module outside tests/ is part of the hand-in. Check
    # against the actual files without importing any package code during verify.
    for tid in rosters["agent-v7"]:
        task = json.loads((ROOT / "tasks" / tid / "task.json").read_bytes(), object_pairs_hook=unique)
        if task["grader"] == "repo_python":
            prefix = f"tasks/{tid}/workspace/"
            modules = sorted(p[len(prefix):] for p in seen if p.startswith(prefix)
                             and p.endswith(".py") and not p.startswith(prefix + "tests/"))
            names = task.get("submission_files")
            require(modules and isinstance(names, list) and all(isinstance(n, str) for n in names)
                    and sorted(names) == modules, f"{tid} 工程交付清单与源码不符")
    return info


def catalog(suite):
    import external_suite, suites
    require(suite in SUITES, "未知题单")
    ids = suites.load_suite(str(ROOT / "suites" / (suite + ".json")))["task_ids"]
    rows = {}
    for tid in ids:
        task = external_suite.load_task_dir(ROOT / "tasks" / tid)
        rows[tid] = (task, external_suite.task_fingerprint(task, public=True))
    return rows


def binding(info):
    return {k: info[k] for k in ("version", "commit", "test_id")}


def repeat_range(n):
    require(type(n) is int and 1 <= n <= 100, "每次交卷需包含 1 到 100 遍")
    return range(n)


def select(runs, tasks, arm, experiment, repeats):
    """Select complete cells without interpreting provider outages as wrong answers."""
    import integrity, outcomes, provenance
    integrity.require_intact(str(runs))
    rows = [r for p in sorted(runs.glob("attempts_*.jsonl")) for r in integrity.iter_jsonl(p)
            if r.get("task_id") in tasks and r.get("arm") == arm]
    exp_ids = {provenance.experiment_id(r) for r in rows}
    if experiment is None:
        require(len(exp_ids) == 1, f"请确认已完成作答。多组实验请用 --experiment 指定其中之一 {sorted(exp_ids)}")
        experiment = exp_ids.pop()
    selected = {}
    for row in rows:
        if provenance.experiment_id(row) != experiment:
            continue
        tid, rep = row["task_id"], outcomes.checked_rep(row)
        require(row.get("task_sha") == tasks[tid][1], f"{tid} 作答题目指纹不符")
        require(rep in repeat_range(repeats), "遍次超出配置，不能选择性删去遍次")
        key = tid, rep
        if key in selected and outcomes.completed(selected[key]) and outcomes.completed(row):
            raise ValueError(f"{tid} 第 {rep} 遍有重复答卷")
        selected[key] = outcomes.resume_record(selected.get(key), row)
    missing = [f"{t}/{i}" for t in tasks for i in repeat_range(repeats)
               if (t, i) not in selected or not outcomes.completed(selected[t, i])]
    require(not missing, "缺少已完成答卷，请续跑 " + ", ".join(missing[:8]))
    return experiment, selected


def export(info, runs, suite, arm, experiment, repeats, output):
    import handoff, integrity, isolation
    tasks = catalog(suite)
    require(runs.is_dir() and not isolation.is_link_like(runs), "未找到安全的作答目录")
    with integrity.maintenance_lock(str(runs)):
        experiment, rows = select(runs, tasks, arm, experiment, repeats)
        models = {r["model"] for r in rows.values()}
        require(len(models) == 1, "不能混用模型")
        doc = dict(schema=SCHEMA, **binding(info), suite=suite, arm=arm, experiment=experiment,
                   model=models.pop(), repeats=repeats, entries=[])
        payloads = {}
        for tid, (task, public_sha) in tasks.items():
            for rep in repeat_range(repeats):
                row = rows[tid, rep]
                rid = row["rid"]
                require(re.fullmatch("[0-9a-f]{12}", rid), "无效作答 ID")
                require(not row.get("archive_issues") and not row.get("leak_suspect"),
                        f"{tid} 存在归档异常或泄漏嫌疑，请先检查原件")
                work = runs / "_logs" / rid / "work"
                for parent in (runs, runs / "_logs", work.parent, work):
                    require(parent.is_dir() and not isolation.is_link_like(parent), f"归档缺失或不安全 {rid}")
                if task["grader"] == "repo_python":
                    try:
                        sources = handoff.read_project(work, task)
                    except handoff.InvalidDelivery as exc:
                        # Omit the entire project. Unsafe archives and I/O failures still stop export.
                        print(f"{tid} r{rep} 按未交处理，{exc}", file=sys.stderr)
                        sources = {}
                    for name, data in sources.items():
                        payloads[f"{rid}/{name}"] = data
                else:
                    name, = filenames(task)
                    data = handoff.read_file(work, name, MAX_FILE)
                    # The runner always seals a two-turn answer, even when the model submitted nothing.
                    require(data is not None or name != "delivery.json", f"{tid} 缺少跑题器封存的交付记录")
                    if data is not None:
                        payloads[f"{rid}/{name}"] = data
                require(sum(map(len, payloads.values())) <= MAX_TOTAL, "答卷过大")
                # 历史账本缺失的质量字段沿用缺失状态，不能据此声称已验证或从未重抽。
                quality = {key: row[key] for key in QUALITY_FIELDS if key in row}
                doc["entries"].append(dict(task_id=tid, task_sha=public_sha, rid=rid, rep=rep,
                                           status=row["status"], wall_s=row["wall_s"],
                                           sha256=delivery_digest(task, rid, payloads), **quality))
    validate(doc, info, tasks, payloads)
    with zipfile.ZipFile(output, "x") as z:
        payloads["submission.json"] = json.dumps(doc, ensure_ascii=False, sort_keys=True).encode()
        for name, data in sorted(payloads.items()):
            z.writestr(zipfile.ZipInfo(name), data)
    missing = sum(entry["sha256"] is None for entry in doc["entries"])
    print(f"已导出 {len(doc['entries'])} 份答卷，{missing} 份未交文件。{output}")


def validate(doc, info, tasks, payloads):
    import outcomes
    require(doc["schema"] == SCHEMA and binding(doc) == binding(info), "版本、提交或测试包不匹配")
    require(set(doc) == {"schema", "version", "commit", "test_id", "suite", "arm", "model", "experiment",
                         "repeats", "entries"}, "答卷清单字段不符合约定")
    for key in ("arm", "model", "experiment"):
        require(isinstance(doc[key], str) and 0 < len(doc[key]) <= 256 and doc[key].isprintable(), "实验信息无效")
    require(re.fullmatch("[0-9a-f]{24}", doc["experiment"]), "实验标识无效")
    expected = {(t, i) for t in tasks for i in repeat_range(doc["repeats"])}
    rids, names = set(), set()
    require(type(doc["entries"]) is list and len(doc["entries"]) == len(expected), "答卷总数不符")
    for row in doc["entries"]:
        require(set(row) - QUALITY_FIELDS == {"task_id", "task_sha", "rid", "rep", "status", "wall_s", "sha256"},
                "作答字段不符合约定")
        tid, rep, rid = row["task_id"], row["rep"], row["rid"]
        require(type(rep) is int and (tid, rep) in expected, "题号或遍次重复或越界")
        expected.remove((tid, rep))
        require(re.fullmatch("[0-9a-f]{12}", rid) and rid not in rids, "作答 ID 非法或重复")
        rids.add(rid)
        task, public_sha = tasks[tid]
        require(row["task_sha"] == public_sha, f"{tid} 题目指纹不符")
        require(isinstance(row["status"], str) and outcomes.completed(row), "作答状态无效")
        if "unverified" in row:
            require(type(row["unverified"]) is bool, "复测标志无效")
        if "resampled" in row:
            require(type(row["resampled"]) is int and row["resampled"] >= 0, "复测标志无效")
        require(type(row["wall_s"]) in (int, float) and math.isfinite(row["wall_s"]) and row["wall_s"] >= 0,
                "用时无效")
        require(row["sha256"] is not None or not task.get("revision_prompt"), f"{tid} 缺少两轮交付记录")
        require(delivery_digest(task, rid, payloads) == row["sha256"], f"{tid} 交付物缺失或摘要不符")
        names.update(f"{rid}/{name}" for name in filenames(task) if f"{rid}/{name}" in payloads)
    require(not expected and names == set(payloads), "存在遗漏或额外交付物")


def unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "清单键重复")
    return obj


def load_submission(path, info):
    # Stored members only. Never use an archive path to write to the filesystem.
    require(path.stat().st_size <= MAX_TOTAL + (2 << 20), "交卷包过大")
    with zipfile.ZipFile(path) as z:
        files = z.infolist()
        require(len(files) <= 801 and len(files) == len(set(z.namelist())), "成员重复或过多")
        require(sum(f.file_size for f in files) <= MAX_TOTAL + (1 << 20), "成员总大小超限")
        for entry in files:
            require(entry.compress_type == zipfile.ZIP_STORED and entry.file_size == entry.compress_size
                    and entry.file_size <= MAX_FILE and entry.orig_filename == entry.filename
                    and stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFREG)
                    and not entry.flag_bits & 1, "交卷包中有非法文件")
        require(z.getinfo("submission.json").file_size <= 1 << 20, "清单过大")
        doc = json.loads(z.read("submission.json"), object_pairs_hook=unique)
        tasks = catalog(doc["suite"])
        data = {f.filename: z.read(f) for f in files if f.filename != "submission.json"}
    validate(doc, info, tasks, data)
    return doc, tasks, data


def score(bundle, host, image_name):
    import external_suite, isolation, outcomes
    import grade_runs
    doc, tasks, data = bundle
    image = None
    if not host:
        image = isolation.docker("image", "inspect", "--format", "{{.Id}}", image_name, check=True).stdout.strip()
        require(image, "请先构建评分镜像")
    results, dimensions = [], {}
    for row in doc["entries"]:
        tid = row["task_id"]
        task = tasks[tid][0]
        dim = task["dimension"]
        # Only after checking the public fingerprint, bind to this grader's private rubric.
        fingerprint = external_suite.task_fingerprint(task)
        att = dict(row, task_sha=fingerprint, graded=True)
        with tempfile.TemporaryDirectory(prefix="dsh-submit-") as tmp:
            work = Path(tmp) / "_logs" / row["rid"] / "work"
            work.mkdir(parents=True)
            for name in filenames(task):
                member = f"{row['rid']}/{name}"
                if member in data:
                    path = work / name
                    path.parent.mkdir(exist_ok=True)
                    path.write_bytes(data[member])
            result = grade_runs.grade_one(att, str(ROOT / "tasks"), tmp, use_docker=not host, image=image)
        require(outcomes.usable(result) and result.get("grading_id"),
                f"{tid} 评分未完成，请检查评分环境后重试。{result.get('detail', {}).get('grader_error', '')}")
        result["dimension"] = dim
        result["public_task_sha"] = row["task_sha"]
        # 成绩中用 null 明示旧账本未记录的状态，和已知的 false / 0 区分。
        result.update(unverified=row.get("unverified"), resampled=row.get("resampled"))
        results.append({k: v for k, v in result.items() if k not in ("detail", "grader_node", "graded_at")})
        cells = dimensions.setdefault(dim, {"passed": 0, "total": 0})
        cells["passed"] += int(result["pass"])
        cells["total"] += 1
        print(f"{tid}  r{row['rep']}  {result['status']}  {'通过' if result['pass'] else '未通过'}")
    passed = sum(r["pass"] for r in results)
    issues = outcomes.quality_issues(results)
    print(f"合计 {passed}/{len(results)}" + ("，" + "，".join(issues) if issues else ""))
    return dict(doc, schema="dsh-scores-1", entries=results, dimensions=dimensions, passed=passed,
                total=len(results), flagged=bool(issues), quality_issues=issues, execution="host" if host else image)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    info = verify(runtime=sys.argv[1:2] in (["export"], ["score"]))
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT / "bench"))
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("verify", help="校验当前分包")
    if info["role"] == "test":
        p = sub.add_parser("export", help="导出指定题单的完整答卷")
        p.add_argument("--runs", type=Path, default=ROOT / "runs_pre")
        p.add_argument("--config", type=Path, default=ROOT / "config.json")
        p.add_argument("--suite", choices=SUITES, default=SUITES[0])
        p.add_argument("--experiment")
        p.add_argument("--out", type=Path, required=True)
    else:
        p = sub.add_parser("score", help="核验并离线评分，默认使用本地 Docker 镜像")
        p.add_argument("submission", type=Path)
        p.add_argument("--out", type=Path, default=Path("../scores.json"))
        p.add_argument("--image", default="localhost/dsh-grader:1", help="已预装的可信评分镜像")
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--check", action="store_true", help="仅验卷，不执行答卷代码")
        mode.add_argument("--host", action="store_true", help="仅用于可信答卷，会在宿主机执行提交的代码")
    args = parser.parse_args()
    if args.command == "export" or (args.command == "score" and not args.check):
        require(ROOT not in args.out.resolve().parents, "请用 --out 把答卷或成绩写到分包目录外")
    if args.command == "verify":
        print(f"DSH-Bench {info['version']} {info['role']} {info['commit']} 校验通过")
    elif args.command == "export":
        import run_bench
        cfg = run_bench.load_cfg(args.config)
        export(info, args.runs, args.suite, cfg.get("base_arm") or "std", args.experiment,
               cfg.get("pre_repeats", 2), args.out)
    else:
        bundle = load_submission(args.submission, info)
        print(f"已核验 {len(bundle[0]['entries'])} 份答卷")
        if args.check:
            return
        require(not args.out.exists(), "输出已存在，请指定新的 --out 路径")
        report = score(bundle, args.host, args.image)
        with args.out.open("x", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2, allow_nan=False)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, OverflowError, subprocess.SubprocessError,
            zipfile.BadZipFile) as exc:
        sys.exit(f"交卷或评分失败。{exc}")
