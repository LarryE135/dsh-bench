#!/usr/bin/env python3
"""生成并同步 suites/*.json 分级套件清单。

套件说明：
  - v2-core.json       ：98 题（当前主测）；v1-core.json 保留原 103 题供历史复核
  - plugin-stress.json ：10 题（零污染 CC0 多文件工程 + 高频批量管线压测）
  - quick.json         ：24 题（覆盖原有 10 个能力轴、24 个独立簇，适合插件 PR 快速回归）
  - permissive.json    ：85 题（从 full-trusted 剔除仅限研究的 LCB 题）
  - full-trusted.json  ：108 题（v2-core + plugin-stress 正式配对）
  - full.json          ：113 题（v1-core + plugin-stress 历史复核）
  - agent-hard.json    ：32 道固定题，包含 12 道 agent_v2、10 道插件压测和 10 道 v1 锚题
  - agent-pilot.json   ：8 道分层预跑题，全部来自 agent-hard
  - agent-v3-pilot / agent-v3 / agent-challenge 为 8、18、32 题的嵌套题单
  - agent-v4.json      ：8 题（每维度 2 题，含 3 道两轮衔接交付题与多模块并发工程题）
  - agent-v7.json      ：4 题（缓存故障定位、跨期补记、多方授权和跨站对账）
  - agent-v6.json      ：8 题（限时算法、整批重算与四道两轮交付）
  - agent-v5.json      ：8 题（限时算法、口述史与函件、信息推理、记录合并和工作簿）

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
sys.path.insert(0, os.path.join(ROOT, "bench"))
import suites


def main(argv=None):
    ap = argparse.ArgumentParser(description="生成并同步 suites/*.json 分级套件清单")
    ap.add_argument("--check", action="store_true", help="只比对、不写文件；不一致时退出码 1")
    a = ap.parse_args(argv)
    rows = list(csv.DictReader(open(os.path.join(ROOT, "manifest", "manifest.csv"), encoding="utf-8-sig")))
    main_rows = [r for r in rows if r["role"] == "main"]
    plugin_rows = [r for r in rows if r["role"] == "suite" and r["batch"] == "plugin_v1"]

    diagnostic = {r["task_id"] for r in rows if r["role"] == "diagnostic"}
    if diagnostic != suites.DIAGNOSTIC_ONLY or len(main_rows) != suites.DEFAULT_CORE_SIZE:
        ap.error("主测或诊断角色与发行题单不符，请在未经校准的发行题库上同步套件")
    # 原顺序决定历史清单，不能在读取旧报告时按当前资格缩小原计划。
    v1_core = [r["task_id"] for r in rows if r["role"] in ("main", "diagnostic")]
    v2_core = [r["task_id"] for r in main_rows]
    plugin_stress = [r["task_id"] for r in plugin_rows]
    trusted = v2_core + plugin_stress
    permissive = [r["task_id"] for r in main_rows + plugin_rows if "仅限" not in r["license"]]

    # 24 题快速回归套：覆盖原有 10 个能力轴且每题属于不同独立簇，避开 SSB 纯 VBA 题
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

    anchors = [
        "code-poly-python-react", "code-poly-python-rest-api",
        "office-ssb-37462", "office-ssb-41-47", "office-ssb-47766", "office-ssb-50916",
        "long-chain-44-103", "long-needle-aggr-L-0",
        "long-lb2-66f599ef821e116aacb34099", "long-lb2-671b3cabbb02136c067d5252",
    ]
    new = [r["task_id"] for r in rows if r["role"] == "suite" and r["batch"] == "agent_v2"]
    hard = new + plugin_stress + anchors
    pilot = [
        "code-repo-dispatch-0", "code-repo-stream-0", "pipe-batch-stock-1214", "know-case-policy-1214",
        "long-evidence-restore-1214", "code-repo-ledger-0", "office-ssb-47766", "long-chain-44-103",
    ]
    if len(set(hard)) != 32 or not set(pilot) <= set(hard) or not set(anchors) <= set(v2_core):
        ap.error("agent-hard 固定题单不完整，请在未经校准的发行题库上同步套件")

    v3 = [r["task_id"] for r in rows if r["role"] == "suite" and r["batch"] == "agent_v3"]
    v3_pilot = [
        "code-repo-outbox-0", "code-repo-splice-0",
        "office-self-rebates-2601", "pipe-batch-clearing-2601",
        "know-case-instrument-2601", "know-case-grammar-2601",
        "long-evidence-parcels-2601", "long-evidence-repair-2601",
    ]
    # Avoid counting both revisions of the same stock, measurement or policy exercise.
    replaced = {"pipe-batch-stock-1214", "know-case-lab-1214", "know-case-policy-1214"}
    keep = [tid for tid in new if tid not in replaced]
    stress = [tid for tid in plugin_stress if tid.startswith("pipe-batch-") or tid == "code-repo-migrate-0"]
    challenge = v3 + keep + stress
    if (len(v3) != 18 or len(keep) != 9 or len(stress) != 5
            or len(set(challenge)) != 32 or not set(v3_pilot) <= set(v3)):
        ap.error("agent_v3 固定题单不完整，请同步题目与 manifest")

    v4 = [r["task_id"] for r in rows if r["role"] == "suite" and r["batch"] == "agent_v4"]
    if len(v4) != 8:
        ap.error("agent_v4 固定题单不完整，请同步题目与 manifest")

    v5 = [r for r in rows if r["role"] == "suite" and r["batch"] == "agent_v5"]
    if (len({r["task_id"] for r in v5}) != 8
            or any(sum(r["dimension"] == dim for r in v5) != 2
                   for dim in ("编程", "日常办公", "知识", "长任务注意力"))):
        ap.error("agent_v5 应为四个维度各两题，请同步题目与 manifest")

    v6 = [r for r in rows if r["role"] == "suite" and r["batch"] == "agent_v6"]
    if (len(v6) != 8 or len({r["task_id"] for r in v6}) != 8
            or any(sum(r["dimension"] == dim for r in v6) != 2
                   for dim in ("编程", "日常办公", "知识", "长任务注意力"))):
        ap.error("agent_v6 应为四个维度各两题，请同步题目与 manifest")

    v7 = [r for r in rows if r["role"] == "suite" and r["batch"] == "agent_v7"]
    dimensions = ("编程", "日常办公", "知识", "长任务注意力")
    if len(v7) != 4 or len({r["task_id"] for r in v7}) != 4 or {r["dimension"] for r in v7} != set(dimensions):
        ap.error("agent_v7 须覆盖四个维度，每维度一题")

    mini = ["code-algo-echo-0", "office-self-repertory-6101",
            "know-case-rulings-5101", "long-evidence-inquiry-5101"]
    focus = mini + ["code-algo-mosaic-0", "pipe-batch-vouchers-6101",
                    "know-case-conclave-6101", "long-evidence-prompts-6101"]
    selected = {r["task_id"]: r["dimension"] for r in v5 + v6}
    for ids, n in ((mini, 1), (focus, 2)):
        if (len(set(ids)) != 4 * n or not set(ids) <= selected.keys() or
                any(sum(selected[t] == dim for t in ids) != n for dim in set(selected.values()))):
            ap.error("精简题单须由 agent_v5/v6 的四个维度等量组成")

    defs = {
        "agent-mini": {
            "name": "agent-mini",
            "description": "4 题首次诊断，每维度 1 题，含一次两轮交付。",
            "task_ids": mini,
        },
        "agent-focus": {
            "name": "agent-focus",
            "description": "8 题固定复测，含 agent-mini 四题，每维度 2 题，共 4 道两轮交付。",
            "task_ids": focus,
        },
        "agent-v7": {
            "name": "agent-v7",
            "description": "4 题独立挑战，含缓存故障定位、跨期补记、多方授权和跨站对账。每维度 1 题，共 2 道两轮交付。",
            "task_ids": [r["task_id"] for r in sorted(v7, key=lambda r: dimensions.index(r["dimension"]))],
        },
        "agent-v6": {
            "name": "agent-v6",
            "description": "8 道应用挑战题，覆盖限时算法、规则推理、多次截稿与跨表决策，含 4 道两轮交付题。",
            "task_ids": [r["task_id"] for r in v6],
        },
        "agent-v5": {
            "name": "agent-v5",
            "description": "8 道应用挑战题，覆盖限时算法、跨文档语义判断、信息推理、多路记录合并和 Excel 交付。",
            "task_ids": [r["task_id"] for r in v5],
        },
        "agent-v4": {
            "name": "agent-v4",
            "description": "8 道高难边界与两轮衔接挑战题（每维度 2 题，含 3 道两轮交付任务与多模块并发工程题）。难度待实测。",
            "task_ids": v4,
        },
        "agent-v3-pilot": {
            "name": "agent-v3-pilot",
            "description": "每个维度选两道新题，供基准臂在预跑阶段诊断。",
            "task_ids": v3_pilot,
        },
        "agent-v3": {
            "name": "agent-v3",
            "description": "18 道多阶段任务，覆盖工程、办公、资料应用和长程重建。难度待实测。",
            "task_ids": v3,
        },
        "agent-challenge": {
            "name": "agent-challenge",
            "description": "32 题固定对照，含 18 道 agent_v3、9 道 agent_v2 和 5 道插件压测。全部为自建题。",
            "task_ids": challenge,
        },
        "agent-hard": {
            "name": "agent-hard",
            "description": "长程工具任务对照（32 题，含 12 道新题、10 道插件压测和 10 道 v1 锚题）。难度待实测。",
            "task_ids": hard,
        },
        "agent-pilot": {
            "name": "agent-pilot",
            "description": "agent-hard 的固定子集（8 题）。仅作诊断，先用 pre 预跑。",
            "task_ids": pilot,
        },
        "v2-core": {
            "name": "v2-core",
            "description": "固定主测（98 题）。保留 v1-core 的题序，排除 5 道仅供诊断的 Polyglot 题。",
            "task_ids": v2_core,
        },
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
            "description": "商业友好核心套（85 题）：从 full-trusted 剔除仅限研究的 LCB 题，包含 MIT / Apache-2.0 / CC BY-SA / CC0 题目。",
            "task_ids": permissive,
        },
        "full-trusted": {
            "name": "full-trusted",
            "description": "开跑前从 full 固定排除 5 道低信任单测题，108 题，适用于预先登记的配对比较。",
            "task_ids": trusted,
        },
        "full": {
            "name": "full",
            "description": "原完整题单（113 题 = v1-core 103 + plugin-stress 10）。",
            "task_ids": v1_core + plugin_stress,
        },
    }
    sdir = os.path.join(ROOT, "suites")
    stale = []
    for name, payload in defs.items():
        if name not in ("v1-core", "full") and diagnostic.intersection(payload["task_ids"]):
            ap.error(f"{name} 含仅供诊断的题目")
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
        with open(path, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        print(f"wrote suites/{name}.json ({len(payload['task_ids'])} tasks)")
    if a.check:
        print("套件文件与 manifest 一致" if not stale else "需要重新生成：" + "、".join(stale))
        return 1 if stale else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
