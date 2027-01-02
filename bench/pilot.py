"""基准臂预跑诊断。只读 runs_pre，既不写题，也不替代正式配对分析。"""

from collections import Counter, defaultdict
import os
from statistics import mean

import analyze
import external_suite
import grade_runs
import integrity
import outcomes
import provenance
import suites


def _planned_per_item(cfg, plan):
    """按实际启用臂和预定停止点核算，不能默认双臂五遍。"""
    stages = cfg.get("stages") or {}
    stop = plan["final_stage"]
    if stop not in ("stage1", "stage2") or stop not in stages or "stage1" not in stages:
        raise SystemExit("请先确定 stage1 和 final_stage")
    if plan["base"] not in plan["schedule"]:
        raise SystemExit("正式计划缺少基准臂")
    total = 0
    for arm, spans in plan["schedule"].items():
        previous = []
        for stage, start, end in spans:
            if (
                type(start) is not int
                or type(end) is not int
                or not 0 <= start < end
                or any(max(a, start) < min(b, end) for a, b in previous)
            ):
                raise SystemExit(f"{arm} 的 {stage} 遍次无效或重叠")
            previous.append((start, end))
            total += end - start
    return total


def _exclusion(row):
    detail = row.get("detail") or {}
    if suites.diagnostic_only(row) or detail.get("high_trust") is False:
        return "低信任判分"
    if row.get("leak_suspect"):
        return "疑似越界"
    if row.get("status") == "work_missing" or detail.get("grader_error") == "work_missing":
        return "答卷归档缺失，请恢复归档后补评"
    if "grader_error" in detail:
        return "评分故障"
    return (
        row.get("grade_status")
        if row.get("status") == "ok" and row.get("grade_status")
        else row.get("status") or "未评分"
    )


def assess(cfg, tasks, rows, excluded):
    """诊断和换题共用的准入检查。仅缺计价字段不影响成绩和选题。"""
    reps = cfg.get("pre_repeats", 2)
    if type(reps) is not int or reps < 1:
        raise SystemExit("pre_repeats 需要正整数")
    plan = provenance.plan_stamp(cfg, tasks)
    warnings = []
    diagnostic = {tid for tid, task in tasks.items() if suites.diagnostic_only(task)}
    if diagnostic:
        warnings.append("原题单含仅供诊断的题，无法用于正式计划：" + "、".join(sorted(diagnostic)))
    grouped = defaultdict(dict)
    problems = defaultdict(set)
    expected = set(range(reps))
    for row in excluded:
        problems[row["task_id"]].add(_exclusion(row))
    for row in rows:
        tid = row["task_id"]
        if row["rep"] not in expected:
            problems[tid].add("计划外遍次")
        if row.get("multiple_answers") or row.get("score_conflict"):
            problems[tid].add("同格多答或评分冲突")
        problems[tid].update(outcomes.quality_issues([row]))
        if row.get("usage_log_error") or row.get("usage_ambiguous") or row.get("usage_conflict"):
            problems[tid].add("用量记录写入失败或归属不明")
        if not row.get("rid") or not (row.get("experiment") or {}).get("id"):
            problems[tid].add("缺少答卷或实验标识")
        grouped[tid][row["rep"]] = row

    models = sorted({m for r in rows for m in r["served_models"]})
    if len(models) != 1 or any(analyze.model_unconfirmed(r, cfg) for r in rows):
        warnings.append("服务端模型缺失、混用或不符，核查 usage 的 resp_model")
    if any(
        r.get("model") != plan["model"]
        or (r.get("experiment") or {}).get("model") != plan["model"]
        or (r.get("experiment") or {}).get("model_version_expected") != plan["model_version_expected"]
        or (r.get("experiment") or {}).get("reasoning_effort") != cfg.get("reasoning_effort")
        for r in rows
    ):
        warnings.append("预跑的模型或推理档位与当前配置不符")
    hosts = {r.get("host") for r in rows}
    if rows and (len(hosts) > 1 or not all(hosts)):
        warnings.append("预跑平台缺失或混用")

    previous = os.environ.get("DSHB_GRADE_TIME_SCALE")
    try:
        if cfg.get("grade_time_scale") is not None:
            os.environ["DSHB_GRADE_TIME_SCALE"] = str(cfg["grade_time_scale"])
        for tid, task in tasks.items():
            by_rep = grouped[tid]
            missing = sorted(expected - by_rep.keys())
            if tid in diagnostic:
                problems[tid].add("不计入正式题单，无需补跑")
            elif missing:
                problems[tid].add("缺少有效遍次 " + ",".join(map(str, missing)))
            if by_rep:
                gid = grade_runs._expected_grading_id(
                    task["_task_dir"], cfg.get("external_grader_cmd"), cfg.get("external_grader_version")
                )
                if not gid or any(r.get("grading_id") != gid for r in by_rep.values()):
                    problems[tid].add("评分版本不符或缺失")
    finally:
        if previous is None:
            os.environ.pop("DSHB_GRADE_TIME_SCALE", None)
        else:
            os.environ["DSHB_GRADE_TIME_SCALE"] = previous
    return grouped, problems, models, warnings


def summarize(cfg, tasks, rows, excluded):
    grouped, problems, models, warnings = assess(cfg, tasks, rows, excluded)
    reps = cfg.get("pre_repeats", 2)
    plan = provenance.plan_stamp(cfg, tasks)
    per_item = _planned_per_item(cfg, plan)
    arm = plan["base"]
    diagnostic = {tid for tid, task in tasks.items() if suites.diagnostic_only(task)}
    items, accepted = [], []
    for tid, task in tasks.items():
        by_rep = grouped[tid]
        valid = not problems[tid]
        samples = list(by_rep.values()) if valid else []
        accepted.extend(samples)
        hits = sum(r["pass"] for r in samples)
        failures = Counter(r.get("status", "unknown") for r in samples if r.get("status") != "ok")
        if tid in diagnostic:
            group = "仅供诊断"
        elif not valid:
            group = "待核查"
        elif failures:
            group = "有运行失败"
        elif reps == 1:
            group = "仅一遍"
        else:
            group = "全对" if hits == reps else ("全错" if hits == 0 else "有对有错")
        billed = [
            r["usage"]["cost"]
            for r in samples
            if not r.get("usage_missing") and analyze._nonnegative_number(r["usage"].get("cost"))
        ]
        wall = [r["wall_s"] for r in samples if analyze._nonnegative_number(r.get("wall_s"))]
        items.append(
            {
                "task_id": tid,
                "dimension": task["dimension"],
                "cluster": suites.cluster_of(tid, task),
                "batch": task.get("batch", "base"),
                "group": group,
                "issues": sorted(problems[tid]),
                "passes": hits if valid else None,
                "failures": dict(failures),
                "cost_per_run": mean(billed) if len(billed) == reps else None,
                "wall_p50_s": analyze.pct(wall, 0.5) if len(wall) == reps else None,
                **analyze.tool_batches(samples),
            }
        )
    groups = Counter(item["group"] for item in items)
    if groups["待核查"]:
        warnings.append("核对 pre --plan 与 grade --runs runs_pre，评分问题请补评，不要重抽")
    consistent = not warnings
    cohorts = {}
    for name in sorted({i["batch"] for i in items}):
        part = [i for i in items if i["batch"] == name]
        counts = Counter(i["group"] for i in part)
        cohorts[name] = {"n_tasks": len(part), "groups": dict(counts)}
    billed = [item["cost_per_run"] for item in items if item["cost_per_run"] is not None]
    if len(billed) != len(tasks) and not diagnostic:
        warnings.append("存在未完成或缺账题，不外推总费用")
    return {
        "base": arm,
        "served_models": models,
        "repeats": reps,
        "n_tasks": len(tasks),
        "n_clusters": len({i["cluster"] for i in items}),
        "groups": dict(groups),
        "pre_cells": reps * len(tasks),
        "valid_cells": len(accepted),
        "pass_rate": mean(r["pass"] for r in accepted) if consistent else None,
        "cohorts": cohorts,
        "formal_cells": None if diagnostic else per_item * len(tasks),
        "billed_tasks": len(billed),
        "projected_cost": sum(billed) * per_item if not warnings else None,
        "currency": cfg.get("currency") or "CNY",
        "warnings": warnings,
        "items": items,
        **analyze.tool_batches(accepted),
    }


def report(cfg, config_path, runs, tdir, suite, experiment):
    integrity.require_intact(runs)
    ids = suites.load_suite(suite)["task_ids"]
    tasks = {
        t["task_id"]: t
        for t in external_suite.load_tasks_from_dir(tdir, grader_cmd=cfg.get("external_grader_cmd"))
    }
    missing = set(ids) - tasks.keys()
    if missing:
        raise SystemExit("套件题号不在题库内：" + "、".join(sorted(missing)))
    tasks = {tid: tasks[tid] for tid in ids}
    hashes = {tid: external_suite.task_fingerprint(t) for tid, t in tasks.items()}
    base = cfg.get("base_arm") or "std"

    def match(r):
        tid = r.get("task_id")
        return r if r.get("arm") == base and tid in hashes and r.get("task_sha") == hashes[tid] else None

    result = analyze.load(runs, analyze.load_price(config_path), scope=match, experiment=experiment)
    rows = list(result.get(base, {}).values())
    data = summarize(cfg, tasks, rows, analyze.EXCLUDED)
    data["experiment"] = provenance.select_experiment(rows + analyze.EXCLUDED, experiment)
    data["suite"] = suite
    return data


def render(data):
    print(
        f"预跑诊断 | {data['suite']} | {data['base']} | 实验 {data['experiment']} | "
        f"响应模型 {', '.join(data['served_models']) or '未知'}"
    )
    print(
        f"{data['n_tasks']} 题 / {data['n_clusters']} 簇，完整题的有效答卷 {data['valid_cells']}/{data['pre_cells']} 份。"
        + (f"正式计划 {data['formal_cells']} 份。" if data["formal_cells"] is not None else "")
    )
    print("  ".join(f"{k} {n} 题" for k, n in data["groups"].items()))
    if len(data["cohorts"]) > 1:
        for name, cohort in data["cohorts"].items():
            print(
                f"  {name}（{cohort['n_tasks']} 题） "
                + "  ".join(f"{k} {n}" for k, n in cohort["groups"].items())
            )
    if data["pass_rate"] is not None:
        print(
            f"基准臂通过率 {data['pass_rate']:.1%}（含超时与异常退出），每题 {data['repeats']} 遍，仅作诊断。"
        )
    if data["projected_cost"] is not None:
        print(
            f"按配置单价及各臂与基准臂同成本假设，正式作答约 {data['projected_cost']:.2f} {data['currency']}。"
            "不含预跑、探测与额外重试，不是金额上限。"
        )
    print(f"题号 | 结果 | 通过数 | 末次尝试耗时 P50 秒 | 每份费用 {data['currency']} | 多调用/工具响应")
    for item in data["items"]:

        def fmt(key):
            v = item[key]
            return "—" if v is None else f"{v:.4g}"

        info = item["issues"] + [f"{k}×{n}" for k, n in item["failures"].items()]
        batch = f"{item['multi_tool_turns']}/{item['tool_turns']}" if item["tool_turns"] else "—"
        print(
            f"{item['task_id']} | {item['group']} | {fmt('passes')} | {fmt('wall_p50_s')} | "
            f"{fmt('cost_per_run')} | {batch} {' '.join(info)}"
        )
    for warning in data["warnings"]:
        print("! " + warning)
