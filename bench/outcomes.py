"""作答状态与交付物评分分开：即时、延迟、重评和旧账本共用一个口径。"""
import glob
import json
import os
import re
import sys

import integrity
import provenance
import suites


FAILURE = re.compile(r"(?:timeout|exit-?\d+)\Z")
CONCURRENCY_KEYS = ("max_parallel", "slots_per_arm", "slot_shards")


def condition_values(row, key):
    for src in (row, row.get("experiment"), row.get("run_conditions"), row.get("concurrency")):
        if isinstance(src, dict) and src.get(key) not in (None, ""):
            yield src[key]
    yield from row.get("concurrency_conflicts", {}).get(key, ())


def experiment_metadata(row):
    # 并发也可能由顶层或其他字段提供。实际活跃分片数随剩余工作量变化。
    value = row.get("experiment")
    if isinstance(value, dict):
        return {k: v for k, v in value.items() if k not in CONCURRENCY_KEYS and k != "active_shards"}
    return value


def tied_evidence(rows):
    """并列最新记录中有争议的设计字段和全部已知并发值。不能让展示行的排序裁决证据。"""
    def field(row, key):
        value = experiment_metadata(row) if key == "experiment" else row.get(key)
        return json.dumps(value, sort_keys=True, ensure_ascii=False)  # 区分 false 和 0

    disputed = {key for key in ("experiment", "model", "plan", "host", "unverified", "resampled")
                if len({field(r, key) for r in rows}) > 1}
    for row in rows:
        disputed.update(row.get("attempt_conflicts", ()))
    conditions = {k: sorted({str(v) for r in rows for v in condition_values(r, k)}) for k in CONCURRENCY_KEYS}
    return sorted(disputed), conditions


def structural(row):
    return (row.get("grade_status") == "structural_only"
            or (row.get("detail") or {}).get("mode") == "structural_only")


def normalize(row):
    """返回规范化成绩，不改写输入；待评、评分故障、作答前失败不能变成有效的零分。"""
    if structural(row):
        return {**row, "pass": False, "graded": False, "grade_status": "structural_only",
                "structural_pass": row.get("structural_pass", row.get("pass") is True)}
    if (FAILURE.fullmatch(str(row.get("status"))) and isinstance(row.get("pass"), bool)
            and row.get("graded", True) is True and "grader_error" not in (row.get("detail") or {})):
        detail = dict(row.get("detail") or {})
        detail.setdefault("artifact_pass", row["pass"])
        detail.setdefault("artifact_frac", row.get("frac"))
        return {**row, "pass": False, "frac": 0.0, "detail": detail}
    return row


def has_grade(row):
    """已有判分原件需要保留，诊断题和待核查成绩也包括在内。"""
    # 早期独立预跑文件只有 task_id + pass，没有 status、graded。
    status = row.get("status", "ok")
    return bool((status == "ok" or FAILURE.fullmatch(str(status)))
                and (structural(row) or (row.get("graded", True) is True and isinstance(row.get("pass"), bool)))
                and "grader_error" not in (row.get("detail") or {}))


def usable(row):
    # 题单准入与每次实际判分的信任标记都要核对，尤其是没有标记的旧账本。
    return (has_grade(row) and not row.get("leak_suspect") and not structural(row)
            and not suites.diagnostic_only(row)
            and (row.get("detail") or {}).get("high_trust", True) is not False)


def quality_issues(rows):
    """Evidence required both for experimental comparisons and for using a pilot to select tasks."""
    rows = list(rows)
    issues = []
    if any(r.get("multiple_answers") or r.get("score_conflict") for r in rows):
        issues.append("同一格有多份有效答卷或评分冲突，不能择取一次判定")
    disputed = sorted({field for row in rows for field in row.get("design_conflicts", ())})
    if disputed:
        issues.append("同一格并列最新记录的证据冲突：" + "、".join(disputed))
    if any(r.get("unverified") is not False for r in rows):
        issues.append("存在未验证运行或验证状态未知")
    if any(type(r.get("resampled")) is not int or r["resampled"] != 0 for r in rows):
        issues.append("存在重抽记录或重抽状态未知")
    return issues


def pilot_issues(rows):
    """Check raw evidence before latest-record selection can hide a second answer or a tie."""
    cells = {}
    for row in rows:
        key = (row["task_id"], row.get("task_sha"), row.get("rep"))
        cells.setdefault(key, []).append(normalize(row))
    issues = []
    for (tid, _, rep), cell in cells.items():
        latest = max(map(stamp, cell))
        current = [r for r in cell if stamp(r) == latest]
        reasons = quality_issues(r for r in current if usable(r) or "grader_error" in (r.get("detail") or {}))
        if len({r.get("rid") for r in cell if usable(r)}) > 1:
            reasons.append("同格多份有效答卷")
        if len({(usable(r), r.get("pass"), r.get("frac"), r.get("graded"), r.get("status"),
                 r.get("grade_status"), provenance.grading_key(r)) for r in current}) > 1:
            reasons.append("同戳评分冲突")
        if reasons:
            issues.append(f"{tid} 第 {rep} 遍，" + "，".join(reasons))
    return issues


def stamp(row):
    """同一作答重评时，ts 不变，以 graded_at 决定新旧。"""
    return float(row.get("ts") or 0), float(row.get("graded_at") or 0)


def completed(row, *, inline=False):
    """作答完成不等于已获数值真值。手动/延迟评分可保留待评的 attempts。"""
    status = row.get("status")
    if status != "ok" and not FAILURE.fullmatch(str(status)):
        return False
    if structural(row):
        return True
    if inline:
        return usable(row)
    return row.get("graded", True) is True


# 只有这些状态能确定没有形成有效答卷。未知状态、归档失败或评分标志矛盾时先核查。
NO_ANSWER = frozenset({"provider_error", "dry", "interrupted", "leak_blocked"})


def no_answer(row):
    """旧版 crash 未区分派发前失败与归档故障，缺少明确证据时先核查。"""
    status = row.get("status")
    return status in NO_ANSWER or (status == "crash" and row.get("submitted") is False)


def resume_record(previous, row):
    """仅用于决定是否重新调用模型，不改变报告的先取最新再排除规则。"""
    status = row.get("status")
    cell = (row.get("arm"), row.get("task_id"), row.get("rep"))
    if row.get("attempt_conflicts"):
        raise SystemExit(f"{cell} 原始作答冲突（rid={row.get('rid')}），请核实账本，不会自动重抽。")
    if not completed(row) and status != "work_missing" and not no_answer(row):
        raise SystemExit(f"{cell} 已有状态不明确的记录（{status}，rid={row.get('rid')}），"
                         "请核查原件与账本，不会自动重抽。")
    if previous is None:
        return row
    if no_answer(previous) != no_answer(row):
        fault, answer = (row, previous) if no_answer(row) else (previous, row)
        if stamp(fault)[0] >= stamp(answer)[0]:
            raise SystemExit(f"{cell} 已有答卷与未完成记录的时间冲突。请检查时钟、原件和账本，"
                             "确认后再处理故障记录，不会自动重抽。")
    return row if stamp(row) >= stamp(previous) else previous


def checked_rep(row):
    """JSON 的 false、0.0 在 Python 字典里都等于 0，不能充当第 0 遍。"""
    rep = row.get("rep")
    if type(rep) is not int or rep < 0:
        print(f"作答 {row.get('arm')}/{row.get('task_id')} 的 rep 必须是非负整数，实际为 {rep!r}", file=sys.stderr)
        raise SystemExit(2)
    return rep


def usage_tag(row):
    # 旧账本可能只记录 rid；有显式 tag 时不要再把同名 rid 的请求算进来。
    tag = row.get("tag") or row.get("rid")
    return tag if isinstance(tag, str) and tag else None


def track_usage_owner(row, owners, ambiguous):
    """代理日志没有实验或题目信息。在筛选前核对 tag 能否唯一指向作答。"""
    tag = usage_tag(row)
    if tag:
        identity = (attempt_key(row), row.get("task_sha") or None)
        if owners.setdefault(tag, identity) != identity:
            ambiguous.add(tag)


def attempt_key(row):
    """重评可能把旧题指纹规范化，但不能跨实验、臂、题号或遍次关联。"""
    rep = row.get("rep")
    # 筛选实验前也不能让坏遍号的结果行遮住合法作答；入选后再由 checked_rep 报错。
    rep_key = rep if type(rep) is int else (type(rep), repr(rep))
    return (provenance.experiment_id(row), row.get("arm"), row.get("task_id"), rep_key, row.get("rid"))


def attempt_conflicts(rows):
    """原始作答不可重评。同一作答的副本须保留相同证据，比较时区分 false 和 0。"""
    first, conflicts = {}, {}
    for row in rows:
        if not row.get("rid"):
            continue
        key = attempt_key(row)
        previous = first.setdefault(key, row)
        if previous is row:
            continue
        for field in previous.keys() | row.keys():
            if field == "tag":
                equal = usage_tag(previous) == usage_tag(row)
            else:
                equal = (field in previous and field in row
                         and json.dumps(previous[field], sort_keys=True) == json.dumps(row[field], sort_keys=True))
            if not equal:
                conflicts.setdefault(key, set()).add(field)
    return {key: sorted(fields) for key, fields in conflicts.items()}


def stale_scores(runs):
    """失败账只挂起重评时已失效的原行。补评成功后的新评分不受旧故障影响。"""
    return {r["stale_score"] for r in integrity.iter_jsonl(os.path.join(runs, "_regrade_failures.jsonl"))
            if r.get("stale_score")}


def result_rows(path, stale=None):
    if stale is None:
        stale = stale_scores(os.path.dirname(path))
    for row in integrity.iter_jsonl(path):
        if stale and provenance.digest(row) in stale:
            row = {**row, "pass": None, "grade_status": "pending"}
        yield row


def ledger_rows(runs, *, prefer_attempt=False, arm=None):
    """同一作答：续跑以原始作答为准，汇总以评分为准。不同 rid 仍由调用者按题、遍和时间选最新。

    仅有 results 的即时评分和旧账本也能读取。仅有 attempts 的新作答必须遮住旧成绩，不能参与计分。
    """
    integrity.require_reviewed(runs)
    seen = set()
    stale = stale_scores(runs)
    # 旧评分可能已按 rid 取了首条。先核对全部原始副本，再决定使用原始行还是评分行。
    attempts = [row for path in sorted(glob.glob(os.path.join(runs, "attempts_*.jsonl")))
                for row in integrity.iter_jsonl(path) if arm is None or row.get("arm") == arm]
    conflicts = attempt_conflicts(attempts)
    results = (row for path in sorted(glob.glob(os.path.join(runs, "results_*.jsonl")))
               for row in result_rows(path, stale) if arm is None or row.get("arm") == arm)
    primary, secondary = ("attempts", "results") if prefer_attempt else ("results", "attempts")
    for kind in (primary, secondary):
        for row in attempts if kind == "attempts" else results:
            if row.get("rid"):
                key = attempt_key(row)
                if kind == primary:
                    seen.add(key)
                elif key in seen:
                    continue
                if key in conflicts:
                    fields = conflicts[key]
                    row = dict(row, attempt_conflicts=fields, evidence_disputed=fields,
                               design_conflicts=sorted(set(row.get("design_conflicts", ())).union(fields)))
                    if "tag" in fields:
                        row["usage_conflict"] = True
            if kind == "attempts" and not prefer_attempt:
                row = {**row, "pass": None, "grade_status": "pending" if completed(row) else "skipped"}
            yield row
