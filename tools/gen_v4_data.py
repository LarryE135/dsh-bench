#!/usr/bin/env python3
"""Generate the six file-based agent_v4 tasks (including three two-turn handoff tasks) for a given seed."""

import argparse
import random
import sys
from pathlib import Path

from challenge import compact, dispatch, reconstruction, v4_tasks

SEED = 4101

# Task builders: (prefix, dimension, name, builder, is_two_turn)
SPECS = (
    ("office-self", "日常办公", "staffing", dispatch.staffing, False),
    ("pipe-batch", "日常办公", "budgetrev", v4_tasks.budgetrev, True),
    ("know-case", "知识", "statute", v4_tasks.statute, True),
    ("know-case", "知识", "origin", v4_tasks.origin, False),
    ("long-evidence", "长任务注意力", "transit", lambda rng: reconstruction.transit(rng, free_transfers=True), False),
    ("long-evidence", "长任务注意力", "recovery", v4_tasks.recovery, True),
)


def generate(root, seed=SEED):
    for prefix, dimension, name, build, two_turn in SPECS:
        cluster = f"{prefix}-{name}"
        tid = f"{cluster}-{seed}"
        rng = random.Random(f"{seed}/{cluster}")
        meta = {
            "task_id": tid,
            "role": "suite",
            "batch": "agent_v4",
            "cluster": cluster,
            "dimension": dimension,
            "license": "自建（CC0）",
            "source": "自建多轮挑战",
            "source_id": f"{cluster}#{seed}",
            "stratum": name,
            "timeout_s": 1800,
        }
        if prefix == "office-self":
            prompt, workspace, answer = build(rng)
            sheet, regions, workbook = answer
            meta.update(
                grader="ssb_cells",
                answer_sheet=sheet,
                answer_position=regions,
                ext="xlsx",
                prompt=prompt
                + " 将 input.xlsx 填妥后另存为 output.xlsx，保留原始材料和模板其余内容。所有结果格都写具体值，包括数值零。",
            )
            hidden = {"golden.xlsx": workbook}
        elif two_turn:
            prompt, rev_prompt, workspace, answer = build(rng)
            meta.update(
                grader="self_json_strict",
                prompt=prompt,
                revision_prompt=rev_prompt,
            )
            hidden = {
                "expected.json": compact({"file": "delivery.json", "json": answer})
            }
        else:
            prompt, workspace, answer = build(rng)
            meta.update(
                grader="self_json_strict",
                prompt=prompt
                + " 最终只需交付 result.json。按指定顶层字段输出，不多不少。id、名称和批号用字符串，数值及 seq 序号用 JSON 整数，另有明确说明的字段按说明。CSV 为带 BOM 的 UTF-8，数据行不保证有序。",
            )
            hidden = {
                "expected.json": compact({"file": "result.json", "json": answer})
            }

        td = root / tid
        td.mkdir()
        files = {"task.json": compact(meta)}
        files.update({"workspace/" + k: v for k, v in workspace.items()})
        files.update({"hidden/" + k: v for k, v in hidden.items()})
        for fname, raw in files.items():
            path = td / fname
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(raw if isinstance(raw, bytes) else raw.encode("utf-8"))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--seed", type=int, default=SEED)
    args = p.parse_args()
    if args.seed < 0 or args.out.exists():
        p.error("使用非负整数种子和不存在的新目录")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    import answers

    args.out.mkdir(parents=True)
    generate(args.out, args.seed)
    answers.pack(str(args.out))
    ids = sorted(t.parent.name for t in args.out.glob("*/task.json"))
    (args.out / "suite.json").write_bytes(
        compact({"name": f"agent-v4-{args.seed}", "task_ids": ids}).encode()
    )


if __name__ == "__main__":
    main()
