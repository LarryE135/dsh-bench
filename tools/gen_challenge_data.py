#!/usr/bin/env python3
"""Generate a separate rotation of the agent_v3 file tasks, preserving the task clusters."""

import argparse
import random
import sys
from pathlib import Path

from challenge import compact, knowledge, office, reconstruction

SEED = 2601
# These extend existing business rules. Keep them paired when pooling old and new results.
RELATED = {
    "parcels": "pipe-batch-stock",
    "instrument": "know-case-lab",
    "charter": "know-case-policy",
}
GROUPS = (
    ("office-self", "日常办公", (office.rebates, office.roster)),
    ("pipe-batch", "日常办公", (office.clearing, office.bundles)),
    (
        "know-case",
        "知识",
        (knowledge.instrument, knowledge.charter, knowledge.grammar, knowledge.catalog),
    ),
    (
        "long-evidence",
        "长任务注意力",
        (
            reconstruction.parcels,
            reconstruction.branches,
            reconstruction.transit,
            reconstruction.repair,
        ),
    ),
)


def generate(root, seed=SEED):
    for prefix, dimension, builders in GROUPS:
        for build in builders:
            cluster = f"{prefix}-{build.__name__}"
            tid = f"{cluster}-{seed}"
            prompt, workspace, answer = build(random.Random(f"{seed}/{cluster}"))
            meta = {
                "task_id": tid,
                "role": "suite",
                "batch": "agent_v3",
                "cluster": RELATED.get(build.__name__, cluster),
                "dimension": dimension,
                "license": "自建（CC0）",
                "source": "自建多阶段交付",
                "source_id": f"{cluster}#{seed}",
                "stratum": build.__name__,
                "timeout_s": 1800,
            }
            if prefix == "office-self":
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
            else:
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
            for name, raw in files.items():
                path = td / name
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
        compact({"name": f"challenge-{args.seed}", "task_ids": ids}).encode()
    )


if __name__ == "__main__":
    main()
