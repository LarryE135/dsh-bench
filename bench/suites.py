#!/usr/bin/env python3
"""套件与题目簇工具：统一管理分级测试套件（suites/*.json）与簇级 bootstrap 分组。

为什么要拆套件：
  - agent-mini / agent-focus（4 / 8 题）是分包使用的嵌套诊断题单，每维度 1 / 2 题。
  - agent-v7（4 题）独立选跑，覆盖缓存故障定位、跨期补记、多方授权和跨站对账。
  - agent-v6（8 题）覆盖条件联动、整批重算和四道两轮交付。
  - agent-v5（8 题）覆盖限时算法、多方语义判断、跨文件重建和工作簿交付；
  - agent-v4（8 题）：每维度 2 题的高难边界与两轮衔接挑战套（含 3 道两轮交付与多模块并发工程题）；
  - agent-v3-pilot / agent-v3 / agent-challenge（8 / 18 / 32 题）覆盖多阶段交付与历史回归；
  - agent-pilot / agent-hard（8 / 32 题）：新一代工具任务的基准臂预跑与固定对照；
  - v2-core（98 题）：当前主测。v1-core（103 题）保留原题号和顺序，供历史复核；
  - quick（24 题）：覆盖原有 10 个能力轴，15–25 分钟快速回归（适合插件 PR 迭代）；
  - plugin-stress（10 题）：零污染自建多文件工程与高频管线压测；
  - permissive（85 题）：排除 LCB 仅限研究题；
  - full-trusted（108 题）：v2-core + plugin-stress 的正式配对题单；
  - full（113 题）：v1-core + plugin-stress，保留原计划供历史复核。
"""
import collections
import hashlib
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
SUITES_DIR = os.path.join(ROOT, "suites")
# 设计阶段的模拟样本数也供精简包使用。精简包不含完整的主测题单。
DEFAULT_CORE_SIZE = 98

# G-F01/G-F02：这五题即使答对也无法通过判分隔离。旧题库和早期账本可能没有
# diagnostic 角色或 high_trust 标记，按题号也要拦截，不能靠重评或重抽取得资格。
DIAGNOSTIC_ONLY = frozenset({
    "code-poly-javascript-promises",
    "code-poly-python-dot-dsl",
    "code-poly-python-grep",
    "code-poly-python-paasio",
    "code-poly-python-pov",
})


def diagnostic_only(task):
    return task.get("role") == "diagnostic" or task.get("task_id") in DIAGNOSTIC_ONLY


def cluster_of(task_id, task_meta=None):
    """把同模板生成的变体题归到同一个独立簇（用于 cluster bootstrap）。

    例如 12 道 long-chain 出自同一生成器模板、9 道 long-needle 是 3 种设计 × 3 档规模，
    题级 bootstrap 会把它们当成独立样本从而低估置信区间宽度（原审计 P1-15）。
    """
    if isinstance(task_meta, dict) and task_meta.get("cluster"):
        return str(task_meta["cluster"])
    if task_id.startswith("long-chain-"):
        return "long-chain"
    for prefix in ("long-needle-", "office-self-", "code-repo-", "pipe-batch-"):
        if task_id.startswith(prefix):
            rest = task_id[len(prefix):]
            head = rest.split("-", 1)[0]
            return prefix + head
    return task_id


def suite_path(name_or_path, root=ROOT):
    if os.path.isfile(name_or_path):
        return os.path.abspath(name_or_path)
    p = os.path.join(root, "suites", name_or_path if name_or_path.endswith(".json") else name_or_path + ".json")
    if os.path.isfile(p):
        return p
    avail = sorted(os.path.splitext(f)[0] for f in os.listdir(os.path.join(root, "suites"))
                   if f.endswith(".json")) if os.path.isdir(os.path.join(root, "suites")) else []
    raise SystemExit(f"找不到套件「{name_or_path}」（可用：{', '.join(avail) or '无'}）")


def load_suite(name_or_path, root=ROOT):
    p = suite_path(name_or_path, root)
    data = json.load(open(p, encoding="utf-8"))
    tids = data.get("task_ids") if isinstance(data, dict) else None
    if not isinstance(tids, list) or not tids or any(not isinstance(t, str) or not t.strip() for t in tids):
        raise SystemExit(f"套件 {p} 需要非空题号列表 task_ids")
    if len(set(tids)) != len(tids):
        raise SystemExit(f"套件 {p} 的 task_ids 含重复题号")
    data["path"] = p
    data["task_ids"] = tids
    data["task_set"] = set(tids)
    return data


def suite_fingerprint(task_ids, tasks_dir):
    """对一组题目的 task.json 内容计算稳定指纹，用于基线快照对齐核查。"""
    h = hashlib.sha256()
    for tid in sorted(set(task_ids)):
        tj = os.path.join(tasks_dir, tid, "task.json")
        h.update(tid.encode("utf-8"))
        h.update(b":")
        if os.path.isfile(tj):
            h.update(hashlib.sha256(open(tj, "rb").read()).hexdigest().encode("ascii"))
        else:
            h.update(b"MISSING")
        h.update(b"\n")
    return h.hexdigest()[:16]


def summarize_suites(root=ROOT):
    sdir = os.path.join(root, "suites")
    tdir = os.path.join(root, "tasks")
    if not os.path.isdir(sdir):
        return []
    out = []
    for fn in sorted(os.listdir(sdir)):
        if not fn.endswith(".json"):
            continue
        s = load_suite(os.path.join(sdir, fn), root)
        dims = collections.Counter()
        lics = collections.Counter()
        clusters = set()
        missing = []
        for tid in s["task_ids"]:
            tj = os.path.join(tdir, tid, "task.json")
            if not os.path.isfile(tj):
                missing.append(tid)
                continue
            t = json.load(open(tj, encoding="utf-8"))
            dims[t.get("dimension", "?")] += 1
            lic = str(t.get("license", "?"))
            lics["仅限研究(LCB)" if "仅限" in lic else ("CC0 自建" if "CC0" in lic else lic.split("（")[0])] += 1
            clusters.add(cluster_of(tid, t))
        description = s.get("description") or ""
        if s["task_set"] & DIAGNOSTIC_ONLY:
            replacement = "full-trusted" if s.get("name") == "full" else "v2-core"
            description = f"仅供历史复核，含诊断题。新主测请用 {replacement}。" + description
        out.append({
            "name": s.get("name") or os.path.splitext(fn)[0],
            "description": description,
            "n_tasks": len(s["task_ids"]),
            "n_clusters": len(clusters),
            "dims": dict(dims),
            "licenses": dict(lics),
            "missing": missing,
            "sha": suite_fingerprint(s["task_ids"], tdir),
        })
    return out


if __name__ == "__main__":
    for row in summarize_suites():
        dims = " / ".join(f"{k}:{v}" for k, v in sorted(row["dims"].items()))
        print(f"{row['name']:15s} {row['n_tasks']:3d} 题（{row['n_clusters']:2d} 独立簇） sha={row['sha']}  [{dims}]")
        if row["description"]:
            print(f"    {row['description']}")
