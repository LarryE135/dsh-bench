#!/usr/bin/env python3
"""Generate the six file tasks of agent-v6 in an independent directory."""

import argparse
import json
import random
import sys
from pathlib import Path

from challenge.appeals import appeals
from challenge.conclave import conclave
from challenge.folio import folio
from challenge.prompts import prompts
from challenge.repertory import repertory
from challenge.vouchers import vouchers

SPECS = (
    ("know-case-folio", "知识", folio),
    ("know-case-conclave", "知识", conclave),
    ("long-evidence-appeals", "长任务注意力", appeals),
    ("long-evidence-prompts", "长任务注意力", prompts),
    ("office-self-repertory", "日常办公", repertory),
    ("pipe-batch-vouchers", "日常办公", vouchers),
)


def dump(value):
    return json.dumps(value, ensure_ascii=False, indent=1) + "\n"


def generate(root, seed):
    ids = []
    for group, dimension, build in SPECS:
        tid = f"{group}-{seed}"
        ids.append(tid)
        # The first frozen folio was seeded by its short name.
        label = "folio" if build is folio else group
        parts = build(random.Random(f"{seed}/{label}"))
        if len(parts) == 4:
            prompt, revision, workspace, answer = parts
        else:
            prompt, workspace, answer = parts
            revision = None
        meta = {
            "task_id": tid,
            "cluster": group,
            "dimension": dimension,
            "batch": "agent_v6",
            "timeout_s": 1800,
            "role": "suite",
            "stratum": group.split("-")[-1],
            "source": "自建应用挑战",
            "source_id": f"{group}#{seed}",
            "license": "自建（CC0）",
            "grader": "self_json_strict",
            "prompt": prompt,
        }
        if revision is not None:
            meta["revision_prompt"] = revision
        if build is repertory:
            sheet, pos, gold = answer
            meta.update(
                grader="ssb_cells", answer_sheet=sheet, answer_position=pos, ext="xlsx"
            )
            hidden = {"golden.xlsx": gold}
        else:
            name = "delivery.json" if revision else "result.json"
            hidden = {"expected.json": dump({"file": name, "json": answer})}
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
    parser.add_argument("--seed", type=int, default=6101)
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
        dump({"name": f"agent-v6-{args.seed}", "task_ids": ids}).encode()
    )


if __name__ == "__main__":
    main()
