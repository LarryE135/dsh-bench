#!/usr/bin/env python3
"""生成并同步 suites/*.json 分级套件清单。

套件说明：
  - v1-core.json       ：103 题（DSH-Bench v1.1 经典主测；know-mmlupro-1706 因标准答案过时移到候补，见审计 G-10）
  - plugin-stress.json ：10 题（零污染 CC0 多文件工程 + 高频批量管线压测）
  - quick.json         ：24 题（覆盖全部 10 个能力轴、24 个独立簇，适合插件 PR 快速回归）
  - permissive.json    ：90 题（100% 商业友好：剔除仅限研究的 LCB 题，含 v1 商业许可题 + plugin-stress）
  - full.json          ：113 题（v1-core + plugin-stress 全量主测）

用法：python tools/build_suites.py [--check]
  --check：只比对，不写文件；与仓库里的套件文件不一致时退出码 1。
"""
import argparse
import csv
import json
import os
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成并同步 suites/*.json 分级套件清单（会覆盖 suites/ 下的 5 个文件）")
    ap.add_argument("--check", action="store_true", help="只比对、不写文件；不一致时退出码 1")
    a = ap.parse_args(argv)
    rows = list(csv.DictReader(open(os.path.join(ROOT, "manifest", "manifest.csv"), encoding="utf-8-sig")))
    main_rows = [r for r in rows if r["role"] == "main"]
    plugin_rows = [r for r in rows if r["role"] == "suite" and r["batch"] == "plugin_v1"]

    v1_core = [r["task_id"] for r in main_rows]
    plugin_stress = [r["task_id"] for r in plugin_rows]
    full = v1_core + plugin_stress
    permissive = [r["task_id"] for r in main_rows + plugin_rows if "仅限" not in r["license"]]

    # 24 题快速回归套：覆盖全部 10 个能力轴且每题属于不同独立簇，避开 SSB 纯 VBA 题
    def pick_by(pred, n):
        return [r["task_id"] for r in main_rows + plugin_rows if pred(r)][:n]

    vba_skip = {"office-ssb-105-24", "office-ssb-374-31", "office-ssb-414-20"}
    quick = (
        pick_by(lambda r: r["task_id"].startswith("code-lcb-") and r["stratum"] == "medium", 1)
        + pick_by(lambda r: r["task_id"].startswith("code-lcb-") and r["stratum"] == "hard" and r["grader"] == "lcb_stdio", 1)
        + pick_by(lambda r: r["task_id"].startswith("code-lcb-") and r["grader"] == "lcb_functional", 1)
        + pick_by(lambda r: r["grader"] == "polyglot_python", 2)
        + pick_by(lambda r: r["grader"] == "polyglot_javascript", 1)
        + ["code-repo-ledger-0", "code-repo-scheduler-0", "code-repo-acl-0", "code-repo-cache-0"]
        + pick_by(lambda r: r["grader"] == "ssb_cells" and r["task_id"] not in vba_skip, 2)
        + ["office-self-invoices-0", "office-self-budget-0"]
        + ["pipe-batch-logagg-0", "pipe-batch-cfgdiff-0", "pipe-batch-reconcile-0"]
        + pick_by(lambda r: r["task_id"].startswith("know-mmlupro-"), 2)
        + pick_by(lambda r: r["task_id"].startswith("long-lb2-") and r["stratum"] == "easy", 1)
        + pick_by(lambda r: r["task_id"].startswith("long-lb2-") and r["stratum"] == "hard", 1)
        + ["long-needle-chain-M-0", "long-needle-aggr-L-0"]
        + ["long-chain-32-100"]
    )
    # 保持顺序同时去重
    quick = list(dict.fromkeys(quick))

    defs = {
        "v1-core": {
            "name": "v1-core",
            "description": "DSH-Bench v1.1 经典主测（103 题；know-mmlupro-1706 因标准答案在现行法下过时移到候补，审计 G-10）。",
            "task_ids": v1_core,
        },
        "plugin-stress": {
            "name": "plugin-stress",
            "description": "DSH 插件专项压测（10 题，100% CC0 零污染）：6 道多文件微型工程修 Bug + 4 道高频嵌套文件管线。",
            "task_ids": plugin_stress,
        },
        "quick": {
            "name": "quick",
            "description": "快速回归套（24 题，24 个独立簇，覆盖全部 10 个能力轴），适合插件 PR 迭代 15–25 分钟快速拿信号。",
            "task_ids": quick,
        },
        "permissive": {
            "name": "permissive",
            "description": "100% 商业友好核心套（90 题）：剔除仅限研究的 LCB 题，包含 MIT / Apache-2.0 / CC BY-SA / CC0 题目。",
            "task_ids": permissive,
        },
        "full": {
            "name": "full",
            "description": "完整主测套（113 题 = v1-core 103 + plugin-stress 10），适合发版前全量非劣效检验。",
            "task_ids": full,
        },
    }
    sdir = os.path.join(ROOT, "suites")
    stale = []
    for name, payload in defs.items():
        text = json.dumps(payload, ensure_ascii=False, indent=1) + "\n"
        path = os.path.join(sdir, f"{name}.json")
        if a.check:
            try:
                cur = open(path, encoding="utf-8").read()
            except OSError:
                cur = None
            if cur != text:
                stale.append(name)
            continue
        os.makedirs(sdir, exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"wrote suites/{name}.json ({len(payload['task_ids'])} tasks)")
    if a.check:
        print("套件文件与 manifest 一致" if not stale else "需要重新生成：" + "、".join(stale))
        return 1 if stale else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
