#!/usr/bin/env python3
"""预跑校准：用“标准臂”在候选池上预跑 2 次的结果，定下正式题单。

规则（用户 2026-11-03 决定：简单题保留，当“防退化”底座）：
  1. 判分器报错（grader_error）或 agent 每次都超时/崩溃的题 → 记为“坏题”，剔除并人工复查；
  2. 两次预跑全错的题 → 剔除（对比两臂时它们几乎不提供信息，还白花钱）；
  3. 全对的题 → 保留，标记为 easy 层；部分对的 → medium 层；
  4. 被剔除的正式题，由同来源同分层的候补题按候补顺序补位（候补本身也要有预跑结果且不是全错）。
只用标准臂预跑来选题，不看插件臂的表现——否则等于“挑对插件有利的题”，结果会偏。

用法：python calibrate.py --tasks ../tasks --runs runs_pre --arm std --out ../manifest/final_ids.json --apply
"""
import argparse, glob, json, os, sys
from collections import Counter, defaultdict

import external_suite, integrity, provenance

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass


# 校准只管这三种角色；batch=plugin_v1 的 role=suite 等其它角色的题保持原样（审计 R-10）
CALIBRATED_ROLES = ("main", "reserve", "dropped")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True); ap.add_argument("--runs", required=True)
    ap.add_argument("--arm", default="std"); ap.add_argument("--out", required=True)
    ap.add_argument("--apply", action="store_true", help="把结果写回各题 task.json：入选=main，其余=dropped")
    ap.add_argument("--dry", action="store_true", help="试运行：只打印结果，不写 final_ids.json 也不改 task.json")
    ap.add_argument("--experiment", help="选择预跑实验，旧记录可用 legacy")
    ap.add_argument("--repeats", type=int, default=2)
    a = ap.parse_args()
    if a.repeats < 1:
        ap.error("--repeats must be positive")
    tasks = {}
    hashes = {}
    for entry in os.listdir(a.tasks):
        tdir = os.path.join(a.tasks, entry)
        if os.path.isfile(os.path.join(tdir, "task.json")):
            t = external_suite.load_task_dir(tdir)
            tid = t["task_id"]
            tasks[tid] = t
            hashes[tid] = external_suite.task_fingerprint(t, tdir)
    candidates = []
    skipped = Counter()
    for fp in sorted(glob.glob(os.path.join(a.runs, f"results_{a.arm}_r*.jsonl"))):
        for r in integrity.iter_jsonl(fp):  # 审计 R-06：截断/坏行跳过，不让校准整个崩掉
            if r.get("graded", True) is False or r.get("status") in ("leak_blocked", "dry") or r.get("leak_suspect"):
                continue
            tid, rep = r.get("task_id"), r.get("rep")
            if r.get("arm") != a.arm or tid not in tasks or rep not in range(a.repeats):
                continue
            if r.get("task_sha") != hashes[tid]:
                skipped["题目指纹不同或缺失"] += 1
                continue
            candidates.append(r)
    experiment = provenance.select_experiment(candidates, a.experiment)
    runs = defaultdict(dict)
    for r in candidates:
        if provenance.experiment_id(r) != experiment:
            skipped["另一实验"] += 1
            continue
        by_rep = runs[r["task_id"]]
        rep = r["rep"]
        if rep not in by_rep or (r.get("ts", 0), r.get("graded_at", 0)) >= (by_rep[rep].get("ts", 0), by_rep[rep].get("graded_at", 0)):
            by_rep[rep] = r
    for reason, count in skipped.items():
        print(f"忽略预跑记录 {count} 条（{reason}）")
    incomplete = {tid: sorted(set(range(a.repeats)) - set(rs)) for tid, rs in runs.items()
                  if len(rs) < a.repeats}
    if not runs or incomplete:
        print(f"预跑数据不足，需补跑：{incomplete or a.arm}")
        return 0 if a.dry else 2
    inconsistent = sorted(tid for tid, rs in runs.items()
                          if len({provenance.grading_key(r) for r in rs.values()
                                  if "grader_error" not in (r.get("detail") or {})}) > 1)
    if inconsistent:
        print(f"预跑评分标准不一致，需要重新判分：{inconsistent}")
        return 0 if a.dry else 2
    verdict = {}
    for tid, repeats in runs.items():
        rs = repeats.values()
        if any("grader_error" in (r.get("detail") or {}) for r in rs) or all(r["status"] != "ok" for r in rs):
            verdict[tid] = "broken"
        elif not any(r["pass"] for r in rs):
            verdict[tid] = "all_wrong"
        elif all(r["pass"] for r in rs):
            verdict[tid] = "easy"
        else:
            verdict[tid] = "medium"
    groups = defaultdict(list)  # (source, stratum) -> [task...] 按 main 在前、reserve 按 rank
    for t in tasks.values():
        groups[(t["source"], t.get("stratum"))].append(t)
    final, log = [], []
    for key, ts in sorted(groups.items(), key=lambda kv: str(kv[0])):
        mains = [t for t in ts if t.get("role") == "main"]
        # 审计 R-10：只有 reserve/dropped 能补位；suite（插件压测题）等其它角色不参与选题
        reserves = [t for t in ts if t.get("role") in CALIBRATED_ROLES and t.get("role") != "main"]
        reserves.sort(key=lambda t: t["task_id"])
        keep = [t for t in mains if verdict.get(t["task_id"]) in ("easy", "medium")]
        for t in mains:  # v1.5：没有预跑记录的正式题（例如预跑后才加入的 GPQA）不再被悄悄剔除：保留并标“未预跑”
            if t["task_id"] not in verdict:
                verdict[t["task_id"]] = "unpiloted"; keep.append(t)
                log.append(f"注意：{t['task_id']} 没有预跑记录，按原样保留（层=unpiloted）；建议补跑 pre 后再 calibrate")
        need = len(mains) - len(keep)
        for t in reserves:
            if need <= 0:
                break
            if verdict.get(t["task_id"]) in ("easy", "medium"):
                keep.append(t); need -= 1; log.append(f"补位 {t['task_id']} ← {key}")
        if need > 0:
            log.append(f"注意：{key} 仍缺 {need} 题（候补不够），正式题数相应减少")
        final += [{"task_id": t["task_id"], "layer": verdict[t["task_id"]]} for t in keep]
    for tid, v in sorted(verdict.items()):
        if v in ("broken", "all_wrong"):
            log.append(f"剔除 {tid}: {v}")
    if not a.dry:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        pilot_passes = {tid: [r["pass"] for _, r in sorted(rs.items())]
                        for tid, rs in runs.items() if verdict[tid] != "broken"}
        json.dump({"final": final, "log": log, "experiment": experiment, "pilot_passes": pilot_passes}, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if a.apply and not a.dry:
        chosen = {f["task_id"]: f["layer"] for f in final}
        for tid, t in tasks.items():
            if t.get("role", "main") not in CALIBRATED_ROLES:
                continue  # 审计 R-10：suite 等角色的题不归校准管，role/layer 原样保留，也不重写文件
            t["role"] = "main" if tid in chosen else "dropped"; t["layer"] = chosen.get(tid, verdict.get(tid))
            dst = os.path.join(t["_task_dir"], "task.json")
            json.dump({k: v for k, v in t.items() if k not in ("_task_dir", "_orig_grader", "_layout")},
                      open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    lay = defaultdict(int)
    for f in final:
        lay[f["layer"]] += 1
    print(f"正式题 {len(final)} 道，分层 {dict(lay)}"); print("\n".join(log))


if __name__ == "__main__":
    sys.exit(main())
