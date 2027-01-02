#!/usr/bin/env python3
"""预跑校准：用“标准臂”在候选池上预跑 2 次的结果，定下正式题单。

规则（用户 2026-11-03 决定：简单题保留，当“防退化”底座）：
  1. 判分器报错先补评；agent 每次都超时/异常退出的题 → 记为“坏题”，剔除并人工复查；
  2. 两次预跑全错的题 → 剔除（对比两臂时它们几乎不提供信息，还白花钱）；
  3. 全对的题 → 保留，标记为 easy 层；部分对的 → medium 层；
  4. 被剔除的正式题，由同来源同分层的候补题按候补顺序补位（候补本身也要有预跑结果且不是全错）。
只用标准臂预跑来选题，不看插件臂的表现——否则等于“挑对插件有利的题”，结果会偏。

用法：python calibrate.py --tasks ../tasks --runs runs_pre --arm std --out ../manifest/final_ids.json --apply
"""
import argparse, json, os, shutil, stat, sys, tempfile
from collections import Counter, defaultdict
from pathlib import Path

import analyze, external_suite, integrity, outcomes, pilot, provenance, run_bench, suites

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass


# 校准只管这三种角色；batch=plugin_v1 的 role=suite 等其它角色的题保持原样（审计 R-10）
CALIBRATED_ROLES = ("main", "reserve", "dropped")


def _stage_json(path, value, target):
    mode = target.stat().st_mode if target.exists() else None
    # POSIX 目录可写时 replace 也能覆盖只读文件，不能绕过题库的只读设置。
    if mode is not None and not mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH):
        raise PermissionError(f"文件只读：{target}")
    with path.open("x", encoding="utf-8", newline="\n") as f:
        json.dump(value, f, ensure_ascii=False, indent=1)
        f.flush()
        os.fsync(f.fileno())
    if mode is not None:
        path.chmod(stat.S_IMODE(mode))


def _publish(tasks_dir, out, manifest, changes):
    """先预写全套变更，题库重新装载与计划一致后，最后一步才替换清单。"""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".calibrate-") as tmp:
        staged_manifest = Path(tmp) / "selection.json"
        _stage_json(staged_manifest, manifest, out)
        if not changes:
            os.replace(staged_manifest, out)
            return
        pending = Path(tasks_dir) / run_bench.CALIBRATION_PENDING
        pending.mkdir()  # 异常退出或回滚不完整时保留目录，阻止使用半套角色启动。
        staged, installed = [], []
        try:
            for target, doc in changes.items():
                new = pending / (target.parent.name + ".new")
                backup = pending / (target.parent.name + ".before")
                _stage_json(new, doc, target)
                shutil.copy2(target, backup)
                staged.append((target, new, backup))
            for target, new, backup in staged:
                os.replace(new, target)
                installed.append((target, backup))
            actual = {t["task_id"] for t in external_suite.load_tasks_from_dir(tasks_dir, split="main")}
            expected = {item["task_id"] for item in manifest["final"]}
            if actual != expected:
                raise ValueError(f"写回后主测题与清单不符：{sorted(actual ^ expected)}")
            os.replace(staged_manifest, out)
        except BaseException:
            failed = []
            for target, backup in reversed(installed):
                try:
                    os.replace(backup, target)
                except OSError:
                    failed.append(str(target))
            if failed:
                raise OSError(f"校准回滚未完成，已暂停选题。请核对 {pending} 中的备份与 {failed}")
            shutil.rmtree(pending)
            raise
        shutil.rmtree(pending)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", required=True); ap.add_argument("--runs", required=True)
    ap.add_argument("--arm"); ap.add_argument("--out", required=True)
    ap.add_argument("--config", help="核对当前预跑计划、模型和评分配置")
    ap.add_argument("--apply", action="store_true", help="把结果写回各题 task.json：入选=main，其余=dropped")
    ap.add_argument("--dry", action="store_true", help="试运行：只打印结果，不写 final_ids.json 也不改 task.json")
    ap.add_argument("--experiment", help="选择预跑实验，旧记录可用 legacy")
    ap.add_argument("--repeats", type=int)
    ap.add_argument("--time-scale", type=float, help="复核编程题评分标识时采用的判分时限系数")
    a = ap.parse_args()
    integrity.require_intact(a.runs)
    run_bench.check_calibration(a.tasks)
    cfg = run_bench.load_cfg(a.config) if a.config else {}
    base, repeats = cfg.get("base_arm") or "std", cfg.get("pre_repeats", 2)
    if a.config and (a.arm not in (None, base) or a.repeats not in (None, repeats)):
        ap.error("基准臂或预跑遍次与配置不符")
    a.arm = a.arm or base
    a.repeats = repeats if a.repeats is None else a.repeats
    if type(a.repeats) is not int or a.repeats < 1:
        ap.error("--repeats must be positive")
    tasks = {}
    hashes = {}
    diagnostic = set()
    output = Path(a.out).resolve() if not a.dry else None
    for entry in sorted(os.listdir(a.tasks)):
        tdir = os.path.join(a.tasks, entry)
        if os.path.isfile(os.path.join(tdir, "task.json")):
            if output is not None and (Path(tdir) / "task.json").resolve() == output:
                ap.error("--out 不能覆盖题目文件")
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
    observed = defaultdict(set)

    def match(r):
        if r.get("arm") != a.arm:
            return None
        tid = r.get("task_id")
        if tid in diagnostic:
            skipped["仅供诊断，不参与校准，无需补跑"] += 1
            return None
        if tid not in tasks or tasks[tid].get("role") not in CALIBRATED_ROLES:
            return None
        observed[provenance.experiment_id(r)].add(tid)
        if r.get("task_sha") != hashes[tid]:
            skipped["题目指纹不同或缺失"] += 1
            return None
        candidates.append(r)
        return r

    # 使用与 pilot-report 相同的最新答卷、用量归属和排除规则。计划外遍次也要经过核查。
    result = analyze.load(a.runs, analyze.PRICE_DEFAULT, scope=match, experiment=a.experiment)
    rows = list(result.get(a.arm, {}).values())
    measured = rows + analyze.EXCLUDED
    experiment = provenance.select_experiment(measured, a.experiment)
    selected = [r for r in candidates if provenance.experiment_id(r) == experiment]
    if len(candidates) != len(selected):
        skipped["另一实验"] = len(candidates) - len(selected)
    for reason, count in skipped.items():
        print(f"忽略预跑记录 {count} 条（{reason}）")
    if not measured:
        print(f"预跑数据不足，需补跑：{a.arm}")
        return 0 if a.dry else 2
    if not a.config:
        # 独立入口没有现场配置，仍要求所有答卷符合该实验声明的同一模型、版本和推理档位。
        exp = measured[0].get("experiment") or {}
        cfg = {key: exp.get(key) for key in ("model", "model_version_expected", "reasoning_effort")}
        cfg.update(base_arm=a.arm, pre_repeats=a.repeats)
    # 预跑之后新增、完全没有记录的主测题仍按 unpiloted 处理。只有旧指纹或无效记录的题要补跑。
    sampled = {tid: tasks[tid] for tid in sorted(observed[experiment])}
    if a.time_scale is not None:
        if cfg.get("grade_time_scale") is not None and a.time_scale != cfg["grade_time_scale"]:
            ap.error("--time-scale 与配置中的 grade_time_scale 不符")
        cfg["grade_time_scale"] = a.time_scale
    runs, problems, _, issues = pilot.assess(cfg, sampled, rows, analyze.EXCLUDED)
    issues.extend(outcomes.pilot_issues(selected))
    issues.extend(f"{tid}：" + "，".join(sorted(notes)) for tid, notes in problems.items() if notes)
    if issues:
        ap.error("预跑质量未通过，未写入题单或角色。请核对预跑、归档和评分。" + "；".join(issues[:8]))
    verdict = {}
    for tid, repeats in runs.items():
        rs = repeats.values()
        if all(r.get("status", "ok") != "ok" for r in rs):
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
        manifest = {"schema_version": 2, "final": final, "log": log, "experiment": experiment,
                    "pilot_passes": pilot_passes, "quality": quality}
        changes = {}
        if a.apply:
            for tid, t in tasks.items():
                if t.get("role", "main") not in CALIBRATED_ROLES:
                    continue
                doc = {k: v for k, v in t.items() if k not in ("_task_dir", "_orig_grader", "_layout")}
                doc.setdefault("calibration_role", t.get("role", "main"))
                doc.update(role="main" if tid in selected_ids else "dropped", layer=verdict.get(tid))
                changes[Path(t["_task_dir"]) / "task.json"] = doc
        try:
            _publish(a.tasks, a.out, manifest, changes)
        except (OSError, ValueError) as exc:
            ap.error(f"校准写回失败：{exc}")
    lay = defaultdict(int)
    for f in final:
        lay[f["layer"]] += 1
    print(f"正式题 {len(final)} 道，分层 {dict(lay)}"); print("\n".join(log))


if __name__ == "__main__":
    sys.exit(main())
