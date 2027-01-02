#!/usr/bin/env python3
"""Derive two deterministic, allowlisted DSH distributions from the full release ZIP."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import zipfile

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent / "bench")]
import answers, exchange, pack_package, prompting  # noqa: E402

SHARED = ("exchange", "external_suite", "handoff", "integrity", "isolation", "outcomes",
          "prompting", "provenance", "suites", "winjob")
TEST = ("analyze", "bench", "events", "host_resources", "launch_probe", "leakcheck",
        "preset_fidelity", "run_bench", "sample_size", "usage_proxy")
GRADER = ("answers", "grade", "grade_runs")
FIXED = (1980, 1, 1, 0, 0, 0)


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n").encode()


def subset_answers(blob, tasks):
    """Retain exactly the selected hidden members, including reference files in grading_id."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(answers._xor(blob))) as src, zipfile.ZipFile(out, "w") as dst:
        found = set()
        for info, parts in sorted(answers._safe_members(src), key=lambda item: item[0].filename):
            tid = parts[0]
            if tid not in tasks:
                continue
            data = src.read(info)
            if info.filename in dst.namelist():
                raise ValueError(f"重复评分文件 {info.filename}")
            if parts[1:] == ["expected.json"] and (json.loads(data)["file"],) != exchange.filenames(tasks[tid]):
                raise ValueError(f"交付物约定不一致 {tid}")
            dst.writestr(zipfile.ZipInfo(info.filename, FIXED), data, compress_type=zipfile.ZIP_DEFLATED)
            found.add(tid)
        if found != set(tasks):
            raise ValueError("精简题单缺少评分材料")
    return answers._xor(out.getvalue())


def build(read, out):
    if os.environ.get("DSHB_KEY") or os.environ.get("DSHB_ANSWERS"):
        raise ValueError("发布时请清除 DSHB_KEY 和 DSHB_ANSWERS，使用发行版自带材料")
    common = {p: read(p) for p in ("VERSION", "SOURCE_COMMIT", "LICENSE", "NOTICE",
                                    "docker/Dockerfile", "docker/nodekit-package.json")}
    version = common["VERSION"].decode().strip()
    commit = common["SOURCE_COMMIT"].decode().strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:[.-][A-Za-z0-9]+)*", version) or not re.fullmatch("[0-9a-f]{40}", commit):
        raise ValueError("无效版本或来源提交")
    # Reproduce published kits from their full ZIPs. A missing file in a new
    # build is an error, not evidence that the build uses an older layout.
    legacy = version in ("1.4.0", "1.4.1")
    original_v7 = (version, commit) == ("1.5.0", "513dd8f1e5a1c1a5d16ae51f0e18b53dc61dede5")
    if not (legacy or original_v7) and version != (HERE.parent / "VERSION").read_text(encoding="utf-8").strip():
        raise ValueError(f"不支持拆分 {version}，请使用对应版本的打包工具")
    shared = SHARED if version != "1.4.0" else tuple(m for m in SHARED if m != "winjob")
    for module in shared:
        common[f"bench/{module}.py"] = read(f"bench/{module}.py")
    templates = ("common", "algo_stdio", "office", "workbook")
    for template in templates if legacy else (*templates, "code_repo"):
        common[f"prompts/{template}.md"] = read(f"prompts/{template}.md")
    rosters = {}
    for name in ("agent-mini", "agent-focus") if legacy else exchange.SUITES:
        path = f"suites/{name}.json"
        common[path] = read(path)
        rosters[name] = json.loads(common[path])["task_ids"]
    ids = exchange.roster_ids(rosters, legacy=legacy)
    index = json.loads(read("manifest/workspace_files.json"))
    tasks = {}
    for tid in ids:
        path = f"tasks/{tid}/task.json"
        common[path] = read(path)
        task = tasks[tid] = json.loads(common[path])
        if task["task_id"] != tid or "CC0" not in task["license"] or not index[tid]:
            raise ValueError(f"无效题目 {tid}")
        for name in exchange.filenames(task):
            if task["grader"] == "repo_python" and name not in index[tid]:
                raise ValueError(f"缺少工程交付文件 {tid}/{name}")
        for rel, digest in index[tid].items():
            path = f"tasks/{tid}/workspace/{rel}"
            pack_package._safe_path(path)
            data = read(path)
            if hashlib.sha256(data).hexdigest()[:16] != digest:
                raise ValueError(f"工作区内容不匹配 {path}")
            common[path] = data

    out.mkdir(parents=True, exist_ok=True)
    test = common.copy()
    test["prompts/workbook_ranges.json"] = encode({
        tid: prompting.ssb_range_text(task) for tid, task in tasks.items() if task["grader"] == "ssb_cells"
    })
    allow = json.loads(read("bench/leak_allow.json"))
    test["bench/leak_allow.json"] = encode({k: v for k, v in allow.items() if k == "*" or k in tasks})
    for path in ("bench/fidelity_allow.yml", "overlays/common.patch.yml",
                 "overlays/standard.patch.yml", "overlays/native-ptc.patch.yml"):
        test[path] = read(path)
    if not (legacy or original_v7):
        for path in ("bench/request_quality.py", "bench/flash_compaction.json"):
            test[path] = read(path)
    cfg = json.loads(read("config.example.json"))
    cfg.update(grading="manual", pre_repeats=1, slot_shards=1, max_parallel=1,
               _说明=("精简测试包。默认 std 单遍。pre 默认 agent-mini，使用 --suite agent-focus 可补齐。" if legacy else
                    "精简测试包。默认 std 单遍。pre 默认 agent-mini，用 --suite agent-focus 补齐，或用 --suite agent-v7 单独挑战。"),
               _grading说明="仅支持 manual，作答完成后用 bench/exchange.py export 交卷。")
    cfg["arms"]["ptc"]["enabled"] = False
    test["config.example.json"] = encode(cfg)
    grader = dict(common)
    del grader["docker/nodekit-package.json"]
    grader["docker/Dockerfile"] = read("docker/Grader.Dockerfile")
    grader["tasks/_answers.bin"] = subset_answers(read("tasks/_answers.bin"), tasks)
    deps = read("requirements.txt").decode().splitlines()
    outputs = []
    for role, files, modules in (("test", test, TEST), ("grader", grader, GRADER)):
        for module in modules:
            files[f"bench/{module}.py"] = read(f"bench/{module}.py")
        files["README.md"] = read(f"docs/split-{role}.md")
        needed = ("openpyxl", "pytest", "pyyaml", "zstandard") if role == "test" else ("openpyxl",)
        files["requirements.txt"] = ("\n".join(line for line in deps if line.startswith(needed)) + "\n").encode()
        manifest = dict(role=role, version=version, commit=commit,
                        files={p: exchange.sha(data) for p, data in files.items()})
        if role == "grader":
            manifest["test_id"] = exchange.sha(test["distribution.json"])
        files["distribution.json"] = encode(manifest)
        top = f"dsh-bench-v{version}-{role}"
        path = out / (top + ".zip")
        pack_package._write_package(path, top, ((pack_package._safe_path(p), data, 0o644)
                                               for p, data in sorted(files.items())), FIXED)
        outputs.append(path)
    return outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path, required=True, help="pack_package.py 构建的完整包")
    args = parser.parse_args()
    out = args.zip.parent
    with zipfile.ZipFile(args.zip) as z:
        if len(z.namelist()) != len(set(z.namelist())):
            parser.error("完整包有重名文件")
        paths = build(lambda path: z.read(f"{args.zip.stem}/{path}"), out)
    sums = "".join(f"{pack_package.sha256_file(p)}  {p.name}\n" for p in [args.zip, *paths])
    (out / "SHA256SUMS.txt").write_bytes(sums.encode())
    print(sums, end="")


if __name__ == "__main__":
    main()
