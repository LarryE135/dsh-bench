#!/usr/bin/env python3
"""Read-only breakdown of the four v5 JSON tasks. Never substitute these counts for the grade."""

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))

import answers
import grade


def breakdown(kind, expected, submitted):
    totals = Counter()
    hits = Counter()

    def at(obj, *path):
        for key in path:
            if isinstance(key, int) and isinstance(obj, list) and key < len(obj) or isinstance(obj, dict) and key in obj:
                obj = obj[key]
            else:
                return None
        return obj

    def compare(label, *path):
        totals[label] += 1
        if grade._json_eq(at(expected, *path), at(submitted, *path)):
            hits[label] += 1

    if kind == "rulings":
        for title in expected["draft"]:
            for i in range(4):
                compare("初稿用途", "draft", title, i)
                compare("修订用途", "revision", title, i)
            compare("放行变更", "revision", title, 4)
    elif kind == "inquiry":
        for site in expected:
            for t in (0, 1):
                compare("完整截稿结果", site, t)
                for i, label in enumerate(
                    ("最小损失", "最优数量", "代表顺序", "冲突清单")
                ):
                    compare(label, site, t, i)
    elif kind == "signals":
        for cut, rows in expected.items():
            for key in rows:
                compare(cut + " 场景", cut, key)
    elif kind == "weave":
        for show in expected:
            for i, label in enumerate(("损失", "计数", "掩码序列", "固定列")):
                compare(label, show, i)
    else:
        raise ValueError("仅适用于 agent-v5 的四道 JSON 题")
    return {
        name: {"correct": hits[name], "total": count} for name, count in totals.items()
    }


def diagnose(task_dir, work):
    t = json.loads((task_dir / "task.json").read_bytes())
    if t.get("batch") != "agent_v5" or t["grader"] != "self_json_strict":
        raise ValueError("请选择 agent-v5 的 JSON 题目目录")
    with answers.view(str(task_dir)) as view:
        ref = json.loads((Path(view) / "hidden" / "expected.json").read_bytes())
    obj = grade._answer_object(str(work), ref["file"])
    return {
        "task_id": t["task_id"],
        "diagnostics_only": breakdown(t["stratum"], ref["json"], obj),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task_dir", type=Path, help="题目目录")
    parser.add_argument(
        "work", type=Path, help="归档答卷目录，两轮题须含运行器生成的 delivery.json"
    )
    args = parser.parse_args()
    try:
        print(
            json.dumps(diagnose(args.task_dir, args.work), ensure_ascii=False, indent=2)
        )
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
