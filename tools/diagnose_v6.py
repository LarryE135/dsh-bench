#!/usr/bin/env python3
"""Read-only breakdown of the five v6 JSON tasks. Never substitute these counts for the grade."""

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
            if (
                isinstance(key, int)
                and isinstance(obj, list)
                and key < len(obj)
                or isinstance(obj, dict)
                and key in obj
            ):
                obj = obj[key]
            else:
                return None
        return obj

    def compare(label, *path):
        totals[label] += 1
        if grade._json_eq(at(expected, *path), at(submitted, *path)):
            hits[label] += 1

    if kind == "appeals":
        for hall, snapshots in expected.items():
            for stamp, fields in snapshots.items():
                compare("完整截稿", hall, stamp)
                for key in fields:
                    compare(key, hall, stamp, key)
    elif kind in ("prompts", "vouchers", "conclave", "folio"):
        for phase, title in (("draft", "初稿"), ("revision", "修订")):
            compare(title + "整稿", phase)
            if kind == "folio":
                for k in ("loss", "ways", "order"):
                    compare(title + k, phase, k)
                for code in expected[phase]["gaps"]:
                    compare(title + "强制差额", phase, "gaps", code)
                if phase == "revision":
                    compare("真假分类变化", phase, "moved")
                continue
            for place, item in expected[phase].items():
                compare(title + "完整单位", phase, place)
                if kind == "prompts":
                    prefix = (phase, place)
                    if phase == "revision":
                        for k in ("first", "changed", "drift"):
                            compare(title + k, *prefix, k)
                        prefix += ("boards",)
                    for i in range(8):
                        compare(title + "台面", *prefix, i)
                else:
                    for k, val in item.items():
                        if k in ("eligible", "amounts"):
                            for i in range(len(val)):
                                compare(title + k, phase, place, k, i)
                        else:
                            compare(title + k, phase, place, k)
    else:
        raise ValueError("仅适用于 agent-v6 的五道 JSON 题")
    return {
        name: {"correct": hits[name], "total": count} for name, count in totals.items()
    }


def diagnose(task_dir, work):
    t = json.loads((task_dir / "task.json").read_bytes())
    if t.get("batch") != "agent_v6" or t["grader"] != "self_json_strict":
        raise ValueError("请选择 agent-v6 的 JSON 题目目录")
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
