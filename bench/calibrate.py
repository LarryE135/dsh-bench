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
import argparse, json, os, sys
from collections import Counter, defaultdict

import external_suite, integrity, outcomes, provenance, suites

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
    ap.add_argument("--time-scale", type=float, help="复核编程题评分标识时采用的判分时限系数")
    a = ap.parse_args()
    integrity.require_intact(a.runs)
    if a.repeats < 1:
        ap.error("--repeats must be positive")
    tasks = {}
    hashes = {}
    diagnostic = set()
    for entry in sorted(os.listdir(a.tasks)):
        tdir = os.path.join(a.tasks, entry)
        if os.path.isfile(os.path.join(tdir, "task.json")):
            t = external_suite.load_task_dir(tdir, include_calibration=True)
            tid = t["task_id"]
            if tid in tasks or tid in diagnostic:
                ap.error(f"题号重复：{tid}")
            # 在建立分层和补位名单之前剔除。否则旧主测角色会被当成 unpiloted 再选入。
            if suites.diagnostic_only(t):
                diagnostic.add(tid)
                continue
            tasks[tid] = t
            hashes[tid] = external_suite.task_fingerprint(t, tdir)
    candidates = []
    skipped = Counter()
    for r in outcomes.ledger_rows(a.runs, arm=a.arm):
        tid, rep = r.get("task_id"), r.get("rep")
        if tid in diagnostic:
            skipped["仅供诊断，不参与校准，无需补跑"] += 1
            continue
        if tid not in tasks or (type(rep) is int and rep not in range(a.repeats)):
            continue
        if r.get("task_sha") != hashes[tid]:
            skipped["题目指纹不同或缺失"] += 1
            continue
        candidates.append(r)
    experiment = provenance.select_experiment([r for r in candidates if r.get("status") != "dry"] or candidates,
                                              a.experiment)
    issues = outcomes.pilot_issues(r for r in candidates if provenance.experiment_id(r) == experiment)
    if issues:
        ap.error("预跑质量未通过，未写入题单或角色。" + "；".join(issues[:8]))
    runs = defaultdict(dict)
    for r in candidates:
        if provenance.experiment_id(r) != experiment:
            skipped["另一实验"] += 1
            continue
        by_rep = runs[r["task_id"]]
        rep = outcomes.checked_rep(r)
        if rep not in by_rep or outcomes.stamp(r) >= outcomes.stamp(by_rep[rep]):
            by_rep[rep] = outcomes.normalize(r)
    for tid, rs in runs.items():
        # grader_error 保留给 broken 分支；其余失效记录要补跑，不能复活较旧成绩。
        for rep, r in list(rs.items()):
            if not outcomes.usable(r) and "grader_error" not in (r.get("detail") or {}):
                del rs[rep]
    # 归档缺失/未评分不是坏题：无法判断它会不会做，不能据此把正式题标成 broken 或让候补顶位。
    # 先要求恢复答卷并补评；真正的 grader_error 仍按坏题处理。
    missing_work = sorted(tid for tid, rs in runs.items()
                          if any(r.get("status") == "work_missing"
                                 or (r.get("detail") or {}).get("grader_error") == "work_missing"
                                 for r in rs.values()))
    if missing_work:
        print(f"预跑答卷归档缺失或尚未评分：{missing_work}。请先恢复归档并补评，题集与角色保持不变；"
              "不能把缺归档当作坏题剔除，也不能据此让候补补位。")
        return 0 if a.dry else 2
    for reason, count in skipped.items():
        print(f"忽略预跑记录 {count} 条（{reason}）")
    incomplete = {tid: sorted(set(range(a.repeats)) - set(rs)) for tid, rs in runs.items()
                  if len(rs) < a.repeats}
    if not runs or incomplete:
        print(f"预跑数据不足，需补跑：{incomplete or a.arm}")
        return 0 if a.dry else 2
    inconsistent = []
    with outcomes.grading_scale(a.time_scale):
        for tid, rs in sorted(runs.items()):
            keys = {provenance.grading_key(r) for r in rs.values() if "grader_error" not in (r.get("detail") or {})}
            if not outcomes.same_grading(tid, hashes[tid], keys, task=tasks[tid]):
                inconsistent.append(tid)
    if inconsistent:
        print(f"预跑评分标准不一致，需要重新判分：{inconsistent}")
        return 0 if a.dry else 2
    verdict = {}
    for tid, repeats in runs.items():
        rs = repeats.values()
        if any("grader_error" in (r.get("detail") or {}) for r in rs) or all(r.get("status", "ok") != "ok" for r in rs):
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
    if diagnostic:
        log.append("仅供诊断，不参与校准或补位：" + "、".join(sorted(diagnostic)))
    for key, ts in sorted(groups.items(), key=lambda kv: str(kv[0])):
        # 选题必须按原始设计角色（main/reserve）而不是上一次 --apply 写回的当前角色：
        # 否则先应用实验 A 的题单会污染随后实验 B 的候补顺序（审计 D03）。
        origin = lambda t: t.get("calibration_role") or t.get("role", "main")
        mains = [t for t in ts if origin(t) == "main"]
        # 审计 R-10：只有 reserve/dropped 能补位；suite（插件压测题）等其它角色不参与选题
        reserves = [t for t in ts if origin(t) in CALIBRATED_ROLES and origin(t) != "main"]
        reserves.sort(key=lambda t: t["task_id"])
        keep = [t for t in mains if verdict.get(t["task_id"]) in ("easy", "medium")]
        for t in mains:  # 没有预跑记录的正式题（例如预跑后才加入的 GPQA）不再被悄悄剔除：保留并标“未预跑”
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
    if not a.dry and not final:
        ap.error("校准后正式题单为空，拒绝覆盖原题单和题目角色；请先核对预跑和判分环境")
    if not a.dry:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        selected_ids = {item["task_id"] for item in final}
        pilot_passes = {tid: [r["pass"] for _, r in sorted(rs.items())]
                        for tid, rs in runs.items() if tid in selected_ids}
        unpiloted = sum(1 for item in final if item.get("layer") == "unpiloted")
        quality = {
            "verified": True,
            "complete": unpiloted == 0,
            "unpiloted": unpiloted,
            "arm": a.arm,
            "repeats": a.repeats,
            "experiment": experiment,
            "pilot_issues": [],
            "pilot_digest": provenance.digest([
                experiment, a.arm, a.repeats, final,
                sorted((tid, passes) for tid, passes in pilot_passes.items()),
            ]),
        }
        json.dump({"schema_version": 2, "final": final, "log": log, "experiment": experiment,
                   "pilot_passes": pilot_passes, "quality": quality},
                  open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    if a.apply and not a.dry:
        chosen = {f["task_id"]: f["layer"] for f in final}
        for tid, t in tasks.items():
            if t.get("role", "main") not in CALIBRATED_ROLES:
                continue  # 审计 R-10：suite 等角色的题不归校准管，role/layer 原样保留，也不重写文件
            t.setdefault("calibration_role", t.get("role", "main"))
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
