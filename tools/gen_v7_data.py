#!/usr/bin/env python3
"""Build the two rotatable file tasks in agent-v7. The two Python projects stay fixed."""

import argparse
import json
from pathlib import Path
import random
import sys

from challenge.clearance import clearance
from challenge.closing import closing

SPECS = [
    ("pipe-batch-close", "日常办公", closing),
    ("know-case-clearance", "知识", clearance),
]


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, indent=1) + "\n"


def generate(root, seed):
    ids = []
    for group, dimension, build in SPECS:
        tid = f"{group}-{seed}"
        ids.append(tid)
        prompt, *updates, files, expected = build(random.Random(f"{seed}/{group}"))
        task = dict(task_id=tid, cluster=group, dimension=dimension, batch="agent_v7",
                    timeout_s=1800, role="suite", stratum=group.split("-")[-1],
                    source="自建应用挑战", source_id=f"{group}#{seed}",
                    license="自建（CC0）", grader="self_json_strict", prompt=prompt)
        if updates:
            task["revision_prompt"], = updates
        dest = root / tid
        dest.mkdir()
        (dest / "task.json").write_bytes(dump(task).encode())
        for name, value in files.items():
            path = dest / "workspace" / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(value.encode())
        (dest / "hidden").mkdir()
        target = "delivery.json" if updates else "result.json"
        (dest / "hidden" / "expected.json").write_bytes(dump({"file": target, "json": expected}).encode())
    return ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--seed", type=int, default=7101)
    args = parser.parse_args()
    if args.seed < 0 or args.out.exists():
        parser.error("使用非负整数种子和不存在的新目录")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    import answers

    args.out.mkdir(parents=True)
    ids = generate(args.out, args.seed)
    answers.pack(str(args.out))
    (args.out / "suite.json").write_bytes(dump({"name": f"agent-v7-{args.seed}", "task_ids": ids}).encode())


if __name__ == "__main__":
    main()
