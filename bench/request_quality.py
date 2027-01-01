"""阶段对账和正式报告共用的上游请求口径。一次重试仍是一次请求。"""
from collections import Counter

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


def stage_issues(records, compared_arms):
    """仅合计本次入选答卷已归属的请求。不同实验或阶段之间不能互相稀释。"""
    requests, errors = Counter(), Counter()
    involved = set()
    for arm, rows in records.items():
        for row in rows:
            stage = _stage(row, arm)
            if stage is None:
                continue  # 旧账本不猜阶段，正式比较另行核对原计划和遍次。
            key = provenance.experiment_id(row), stage
            if arm in compared_arms:
                involved.add(key)
            usage = row.get("usage") or {}
            requests[key] += usage.get("requests") or 0
            # 旧快照无错误时不写 upstream_errors，断开已包含在错误总数中。
            errors[key] += usage.get("upstream_errors") or usage.get("incomplete_requests") or 0
    issues = []
    for exp, stage in sorted(involved):
        total, failed = requests[exp, stage], errors[exp, stage]
        if not rate_ok(total, failed):
            detail = f"{failed:g}/{total:g} 次（{failed / total:.2%}）" if total else f"{failed:g} 次（总数未知）"
            issues.append(f"实验 {exp} 的 {stage} 上游非 2xx 或中途断开 {detail}，"
                          f"未满足低于 {ERROR_LIMIT_PERCENT}% 的阶段要求")
    return issues
