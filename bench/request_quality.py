"""阶段对账和正式报告共用的上游请求口径。一次重试仍是一次请求。"""
from collections import Counter

import outcomes
import provenance

ERROR_LIMIT_PERCENT = 2


def response_status(usage):
    if usage.get("incomplete"):
        return "incomplete"
    code = usage.get("status")
    # 200.0 在 Counter 里会与 200 合并，先隔离无法确认的状态。
    return code if type(code) is int else "unknown"


def successful(code):
    return type(code) is int and 200 <= code < 300


def status_counts(statuses):
    return sum(statuses.values()), sum(n for code, n in statuses.items() if not successful(code))


def rate_ok(requests, errors):
    """非 2xx（含中断）须严格低于 2%。无请求时另由正常答卷的模型核验处理。"""
    return errors == 0 or errors * 100 < requests * ERROR_LIMIT_PERCENT


def _stage(row, arm):
    # 冻结臂可以在新计划里被停用，按答卷自己的原计划恢复阶段。
    plan = row.get("plan")
    schedule = plan.get("schedule") if isinstance(plan, dict) else None
    stages = schedule.get(arm) if isinstance(schedule, dict) else None
    if not isinstance(stages, list):
        return None
    for entry in stages:
        if isinstance(entry, list) and len(entry) == 3:
            name, start, end = entry
            if (name in ("stage1", "stage2") and type(start) is int and type(end) is int
                    and start <= row["rep"] < end):
                return name
    return None


def model_unconfirmed(row, config):
    expected = (row.get("experiment") or {}).get("model_version_expected") or config.get("model_version_expected")
    observed = set(row.get("served_models", ()))
    # 任何成功请求都应有模型名。没有成功响应的超时仍是有效失败样本。
    return (bool((row.get("usage") or {}).get("model_missing_requests"))
            or (row.get("status", "ok") == "ok" and not observed)
            or len(observed) > 1 or (bool(expected and observed) and observed != {expected}))


def evidence(arm, row):
    """供阶段对账和单臂快照共用的请求证据，不含其他臂的成绩或答卷。"""
    usage = row.get("usage") or {}
    models = row.get("served_models", ())
    plan = row.get("plan")
    ts, graded_at = outcomes.stamp(row)
    return {
        "arm": arm, "task_id": row["task_id"], "task_sha": row.get("task_sha") or None, "rep": row["rep"],
        "host": row.get("host"), "ts": ts, "graded_at": graded_at,
        "experiment_id": provenance.experiment_id(row), "stage": _stage(row, arm),
        "plan_id": provenance.digest(row.get("plan")), "tag": outcomes.usage_tag(row),
        "requests": usage.get("requests") or 0,
        "served_model": next(iter(models)) if len(models) == 1 else None,
        "model_unconfirmed": model_unconfirmed(row, plan if isinstance(plan, dict) else {}),
        # 旧快照无错误时不写 upstream_errors，断开已包含在错误总数中。
        "errors": usage.get("upstream_errors") or usage.get("incomplete_requests") or 0,
        "usage_log_error": bool(row.get("usage_log_error")),
        "usage_ambiguous": bool(row.get("usage_ambiguous") or row.get("usage_conflict")),
    }


def _group(entry):
    return entry["experiment_id"], entry["stage"], entry["plan_id"]


def _item(entry):
    return entry["task_id"], entry["task_sha"]


def stage_peers(selected, context):
    """只纳入该对照涉及的实验、原计划、阶段和题目版本。"""
    items = {(_group(r), _item(r)) for r in selected if r["stage"]}
    return [r for r in context if (_group(r), _item(r)) in items]


def stage_issues(records, compared_arms, *, peers=()):
    selected = [evidence(arm, row) for arm in compared_arms for row in records[arm]]
    others = [evidence(arm, row) for arm, rows in records.items() if arm not in compared_arms for row in rows]
    # 回放时同一格可能同时来自快照附带的请求和现场账本。只取最新一次作答；
    # 补评没有产生新请求，同 tag 的记账故障也不能被一次补评消除。
    cells = {}
    for r in selected + stage_peers(selected, [*others, *peers]):
        cell = _group(r), r["arm"], _item(r), r["rep"]
        prev = cells.get(cell)
        if prev is None:
            cells[cell] = r
            continue
        if prev == r:
            continue
        latest, old = sorted((prev, r), key=outcomes.stamp, reverse=True)
        if latest["tag"] == old["tag"]:
            # 同一请求日志在冻结和现场对账之间不能无声丢失重试。计数矛盾时暂停，不能择一。
            mismatch = (latest["requests"], latest["errors"]) != (old["requests"], old["errors"])
            latest = dict(latest, usage_log_error=latest["usage_log_error"] or old["usage_log_error"] or mismatch,
                          usage_ambiguous=latest["usage_ambiguous"] or old["usage_ambiguous"])
            # 旧快照的同一份请求可用现场证据核实。两侧都有模型时，补评不能消除矛盾。
            known = [x for x in (latest, old) if "model_unconfirmed" in x]
            if known:
                latest["served_model"] = known[0]["served_model"]
                latest["model_unconfirmed"] = (any(x["model_unconfirmed"] for x in known)
                                                or len({x["served_model"] for x in known}) > 1)
        elif outcomes.stamp(latest) == outcomes.stamp(old):
            latest = dict(latest, usage_ambiguous=True)
        cells[cell] = latest

    requests, errors = Counter(), Counter()
    write_failed, ambiguous = set(), set()
    model_issues, models = set(), {}
    tag_counts = Counter((_group(r), r["tag"]) for r in cells.values() if r["tag"])
    for r in cells.values():
        key = _group(r)
        if r["usage_log_error"]:
            write_failed.add(key)
        if r["usage_ambiguous"] or tag_counts[key, r["tag"]] > 1:
            ambiguous.add(key)
            continue
        if r["stage"]:
            requests[key] += r["requests"]
            errors[key] += r["errors"]
            # 同一组请求既用于错误率分母，也用于核实服务端版本，包含待评臂和冻结的其他臂。
            model = r.get("served_model")
            if r.get("model_unconfirmed", True) or (model and models.setdefault(key, model) != model):
                model_issues.add(key)
    issues = []
    for key in sorted(requests.keys() | write_failed | ambiguous, key=str):
        exp, stage, _ = key
        label = f"实验 {exp} 的 {stage or '未知阶段'}"
        if key in write_failed:
            issues.append(f"{label} 存在用量日志写入失败、补写或计数冲突，请求和费用尚未核实")
        if key in ambiguous:
            issues.append(f"{label} 存在用量标签冲突，无法确认请求归属")
        if key in model_issues:
            issues.append(f"{label} 服务端模型不一致或无法核实，请核对同阶段各臂的响应及快照")
        total, failed = requests[key], errors[key]
        if not rate_ok(total, failed):
            detail = f"{failed:g}/{total:g} 次（{failed / total:.2%}）" if total else f"{failed:g} 次（总数未知）"
            issues.append(f"{label} 上游非 2xx 或中途断开 {detail}，"
                          f"未满足低于 {ERROR_LIMIT_PERCENT}% 的阶段要求")
    return issues
