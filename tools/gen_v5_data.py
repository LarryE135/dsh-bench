#!/usr/bin/env python3
"""Generate four fresh file tasks. The two algorithms, rights letters and XML tool stay fixed."""

import argparse
import json
import random
import sys
from pathlib import Path

from challenge.inquiry import inquiry
from challenge.pooling import pooling
from challenge.signals import signals
from challenge.weave import weave

SPECS = (
    ("know-case-signals", "知识", signals),
    ("long-evidence-inquiry", "长任务注意力", inquiry),
    ("long-evidence-weave", "长任务注意力", weave),
    ("office-self-pooling", "日常办公", pooling),
)


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


def generate(root, seed):
    ids = []
    for group, dimension, build in SPECS:
        tid = f"{group}-{seed}"
        ids.append(tid)
        prompt, workspace, answer = build(random.Random(f"{seed}/{group}"))
        meta = {
            "task_id": tid,
            "cluster": group,
            "dimension": dimension,
            "batch": "agent_v5",
            "timeout_s": 1800,
            "role": "suite",
            "stratum": group.split("-")[-1],
            "source": "自建应用挑战",
            "source_id": f"{group}#{seed}",
            "license": "自建（CC0）",
            "grader": "self_json_strict",
            "prompt": prompt,
        }
        if build is pooling:
            sheet, pos, gold = answer
            meta.update(
                grader="ssb_cells", ext="xlsx", answer_sheet=sheet, answer_position=pos
            )
            hidden = {"golden.xlsx": gold}
        else:
            hidden = {"expected.json": dump({"file": "result.json", "json": answer})}
        td = root / tid
        td.mkdir()
        (td / "task.json").write_bytes(dump(meta).encode())
        for sub, files in (("workspace", workspace), ("hidden", hidden)):
            for key, value in files.items():
                path = td / sub / key
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_bytes(value if isinstance(value, bytes) else value.encode())
    return ids


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=5101)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.seed < 0 or args.out.exists():
        parser.error("使用非负整数种子和不存在的新目录")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    import answers

    args.out.mkdir(parents=True)
    ids = generate(args.out, args.seed)
    answers.pack(str(args.out))
    (args.out / "suite.json").write_bytes(
        dump({"name": f"agent-v5-{args.seed}", "task_ids": ids}).encode()
    )


if __name__ == "__main__":
    main()
