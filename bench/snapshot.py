#!/usr/bin/env python3
"""基线快照：把已跑完的基准臂（如 std / ptc）冻结成轻量 JSON，后续迭代插件臂时无需重跑基准。

用法：
    python bench/snapshot.py --runs runs --arm std --out baselines/std.json [--suite v2-core]
    python bench/analyze.py --runs runs_new --baseline baselines/std.json --base std

安全与防漂移：快照记录了 dsh_version、model、llm_provider、host 平台、以及题目指纹（suite_sha256）。
对比时若模型/DSH 版本/平台不一致，analyze.py 会显式发出警告，并检查锚点题是否漂移。
"""
import hashlib
import argparse
import json
import os
import sys
import time
from collections import defaultdict

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import analyze, integrity, outcomes, request_quality  # noqa: E402


def _suite_digest(records):
    versions = sorted({(r["task_id"], analyze.task_version(r) or "") for r in records})
    return hashlib.sha256(json.dumps(versions, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def _omission(row):
    """排除项只保存重新筛选和健康统计需要的字段，不保存日志、错误正文或答案。"""
    info = {k: row.get(k) for k in ("arm", "task_id", "task_sha", "rep", "host", "status", "grade_status")}
    info["served_models"] = row.get("served_models", [])
    info["usage"] = {k: row["usage"][k] for k in ("requests", "upstream_errors", "incomplete_requests", "model_missing_requests")
                     if k in (row.get("usage") or {})}
    for key in ("usage_log_error", "usage_ambiguous", "usage_conflict", "plan", "design_conflicts",
                "tag", "rid", "ts", "graded_at", "attempt_status"):
        if key in row:
            info[key] = row[key]
    if row.get("experiment"):
        info["experiment"] = {"id": row["experiment"].get("id")}
    if row.get("leak_suspect"):
        info["leak_suspect"] = True
    if "grader_error" in (row.get("detail") or {}):
        info["detail"] = {"grader_error": True}
    if row.get("role") == "diagnostic":
        info["role"] = "diagnostic"
    if (row.get("detail") or {}).get("high_trust") is False:
        info.setdefault("detail", {})["high_trust"] = False
    return info


def export_snapshot(runs_dir, arm, out_path, cfg_path=None, suite_name=None, platform=None, batch=None,
                    tasks_dir=None, experiment=None):
    integrity.require_intact(runs_dir)
    price = analyze.load_price(cfg_path)
    scope = analyze.report_scope(cfg_path, tasks_dir, suite_name, batch, platform)
    analyze.load(runs_dir, price, scope=scope, experiment=experiment, snapshot_arm=arm)
    filtered = analyze.VERSIONED.get(arm, {})
    if not filtered:
        raise SystemExit("过滤后没有任何可导出的基准记录")

    # 历史账本把并发放在 experiment 内。实值已逐行提到顶层，差异必须留给并发核对。
    confirmed = [outcomes.experiment_metadata(r) for r in filtered.values()
                 if r.get("experiment") and "experiment" not in r.get("design_conflicts", ())]
    provenance = confirmed[0] if confirmed else None
    if any(meta != provenance for meta in confirmed):
        raise SystemExit("无法冻结实验元数据不一致的基准臂")

    tids = sorted({k[0] for k in filtered})
    hosts = sorted({r.get("host") or "unknown" for r in filtered.values()})
    compact = []
    for (tid, sha, rep), r in sorted(filtered.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2])):
        compact.append({
            "arm": arm,
            "task_id": tid,
            "task_sha": sha,
            "model": r.get("model"),
            "served_models": r.get("served_models", []),
            "experiment": outcomes.experiment_metadata(r),
            "grading_id": r.get("grading_id"),
            "cluster": r.get("cluster"),
            "rep": rep,
            "rid": r.get("rid"),
            "dimension": r.get("dimension"),
            "source": r.get("source"),
            "stratum": r.get("stratum"),
            "role": r.get("role"),
            "status": r.get("status", "ok"),
            "wall_s": r.get("wall_s") if analyze._nonnegative_number(r.get("wall_s")) else None,
            "graded": r.get("graded", True),
            "pass": bool(r.get("pass")),
            "frac": r.get("frac", 0.0),
            "detail": r.get("detail") or {},
            "host": r.get("host") or "unknown",
            "ts": r.get("ts", 0.0),
            # 同一作答重评时 ts 不变；必须保留真正的评分时间，否则重新导入快照后先后顺序全部退化成同戳。
            "graded_at": r.get("graded_at"),
            "graded_on": r.get("graded_on"),
            **{k: r[k] for k in ("unverified", "resampled", "attempts_wall_s", "queue_s", "backoff_s", "attempt_windows", "usage_conflict", "timing_conflict",
                                   "usage_ambiguous", "usage_log_error", "tag", "plan", "multiple_answers", "score_conflict",
                                   "design_conflicts", "concurrency_conflicts", "evidence_conflict") if k in r},
            "usage": r.get("usage") or {},
            "usage_missing": bool(r.get("usage_missing", False)),
            # 审计 S-02：事件级诊断（工具耗时、裁切返工、真实压缩）也要冻结，否则基线这几列在报告里全变成 0
            "events": r.get("events") if isinstance(r.get("events"), dict) else None,
            # 下游 #12：运行条件（并发、reasoning 档位）随记录保存，报告头才能对上
            **{k: r[k] for k in analyze.RUN_CONDITION_KEYS if r.get(k) is not None},
        })

    excluded = defaultdict(list)
    for r in analyze.EXCLUDED:
        excluded[r["arm"]].append(r)
    omitted = [_omission(r) for r in excluded.get(arm, ())]
    context = analyze.stage_context(analyze.VERSIONED, excluded)
    peers = request_quality.stage_peers([r for r in context if r["arm"] == arm],
                                        [r for r in context if r["arm"] != arm])
    # 只对已知值检查一致性；逐行的未知值不由快照头补齐。
    models = {r["model"] for r in compact if r["model"] is not None}
    if len(models) > 1:
        raise SystemExit("无法冻结包含多个模型的基准臂")
    snap = {
        "schema_version": 1,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "arm": arm,
        "suite": suite_name,
        "suite_digest_kind": "task_versions_v1",
        "suite_sha256": _suite_digest(compact),
        "n_excluded": len(omitted),
        "excluded": omitted,
        "stage_peers": peers,
        "n_stage_peers": len(peers),
        "n_tasks": len(tids),
        "n_records": len(compact),
        "hosts": hosts,
        "dsh_version": provenance.get("dsh_version") if provenance else analyze.measured_dsh_version(runs_dir),
        "experiment": provenance,
        "llm_provider": provenance.get("provider") if provenance else None,
        "upstream": provenance.get("upstream") if provenance else None,
        "model": next(iter(models), None),
        "model_version_expected": provenance.get("model_version_expected") if provenance else None,
        "currency": analyze.CUR,
        "pricing": price,
        "events_saved": True,
        "records": compact,
    }
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = os.fspath(out_path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    os.replace(tmp, out_path)
    return snap


def load_snapshot(path):
    snap, records = load_snapshot_versioned(path)
    return snap, {(tid, rep): r for (tid, _, rep), r in records.items()}


def inference_issues(snap):
    """旧快照缺少的证据不能当成已核验的空清单。仍允许复核历史观测值。"""
    issues = []
    if "excluded" not in snap:
        issues.append("旧基线的排除记录未知")
    if "stage_peers" not in snap or "n_stage_peers" not in snap:
        issues.append("旧基线缺少原阶段请求证据，无法核对各臂重试与记账失败")
    elif any(not all(k in peer for k in ("response_missing", "plan_conflict", "status_conflict", "attempt_status",
                                         "model_unconfirmed", "served_model"))
             for peer in snap["stage_peers"]):
        issues.append("旧基线缺少同阶段其他臂的计划归属、作答状态或成功响应核对结果")
    return issues


def load_snapshot_versioned(path, expected_arm=None):
    """按 (task_id, task_sha, rep) 加载快照记录，保留完整题目指纹。"""
    snap = json.load(open(path, encoding="utf-8"))
    if not isinstance(snap, dict) or snap.get("schema_version") != 1 or not isinstance(snap.get("records"), list):
        raise SystemExit(f"基线快照格式不合法：{path}")
    if expected_arm is not None and snap.get("arm") != expected_arm:
        raise SystemExit(f"基线快照属于 {snap.get('arm')}，期望 {expected_arm}")
    arm = snap.get("arm")
    if not isinstance(arm, str) or not arm.strip():
        raise SystemExit("基线快照缺少有效臂名")
    ver_map = {}
    legacy = "stage_peers" not in snap and "n_stage_peers" not in snap
    if "n_records" in snap and snap["n_records"] != len(snap["records"]):
        raise SystemExit("基线快照的记录数与声明不符")
    for r in snap["records"]:
        if (not isinstance(r, dict) or not isinstance(r.get("task_id"), str) or not r["task_id"].strip()
                or type(r.get("rep")) is not int or r["rep"] < 0 or not outcomes.scored(r)
                or (not legacy and outcomes.low_trust(r))
                or not isinstance(r.get("served_models", []), list)
                or not all(isinstance(m, str) for m in r.get("served_models", []))):
            raise SystemExit("基线快照含无效或未判分的记录")
        if r.get("arm", arm) != arm:
            raise SystemExit(f"基线快照中的记录属于 {r.get('arm')}，期望 {arm}")
        if r.get("experiment") is not None and not isinstance(r["experiment"], dict):
            raise SystemExit("基线快照的实验信息无效")
        key = (r["task_id"], analyze.task_version(r), r["rep"])
        if key in ver_map:
            raise SystemExit(f"基线快照重复记录：{key}")
        ver_map[key] = outcomes.normalize(r)
    if "n_tasks" in snap and snap["n_tasks"] != len({k[0] for k in ver_map}):
        raise SystemExit("基线快照的题数与声明不符")
    # schema 1 早期版本曾对 task.json 而非题目版本集合计算摘要，不能套用新算法。
    if "suite_digest_kind" in snap:
        if snap["suite_digest_kind"] != "task_versions_v1" or snap.get("suite_sha256") != _suite_digest(snap["records"]):
            raise SystemExit("基线快照的题目版本摘要与记录不符")
        if "excluded" not in snap or "n_excluded" not in snap:
            raise SystemExit("基线快照缺少排除记录清单")
    for key in ("model", "experiment"):
        values = [r[key] for r in snap["records"] if r.get(key) is not None and key not in r.get("design_conflicts", ())]
        # 旧版混合已知/未知值时，头部可能为 null，仍应能读取描述数据。
        declared = snap.get(key)
        if declared is None and "suite_digest_kind" not in snap and values:
            declared = values[0]
        if any(v != declared for v in values):
            raise SystemExit(f"基线快照的 {key} 与记录不符或含多种取值")
    omitted = snap.get("excluded", [])
    if not isinstance(omitted, list) or snap.get("n_excluded", len(omitted)) != len(omitted):
        raise SystemExit("基线快照的排除记录数与声明不符")
    seen = set(ver_map)
    for r in omitted:
        if (not isinstance(r, dict) or r.get("arm") != arm or not isinstance(r.get("task_id"), str)
                or not isinstance(r.get("served_models", []), list)
                or not all(isinstance(m, str) for m in r.get("served_models", []))
                or not r["task_id"].strip() or type(r.get("rep")) is not int or r["rep"] < 0):
            raise SystemExit("基线快照含无效排除记录")
        key = (r["task_id"], analyze.task_version(r), r["rep"])
        if key in seen:
            raise SystemExit(f"基线快照排除记录与其他记录重复：{key}")
        seen.add(key)
    peers = snap.get("stage_peers", [])
    if (not isinstance(peers, list) or type(snap.get("n_stage_peers", 0)) is not int
            or snap.get("n_stage_peers", len(peers)) != len(peers)):
        raise SystemExit("基线快照阶段请求记录数与声明不符")
    for peer in peers:
        if (not isinstance(peer, dict) or peer.get("arm") == arm or peer.get("stage") not in ("stage1", "stage2")
                or not all(isinstance(peer.get(k), str) and peer[k] for k in ("arm", "task_id", "plan_id", "experiment_id"))
                or not all(k in peer and (peer[k] is None or isinstance(peer[k], str)) for k in ("task_sha", "tag"))
                or not all(peer.get(k) is None or analyze._nonnegative_number(peer[k]) for k in ("ts", "graded_at"))
                or type(peer.get("rep")) is not int or peer["rep"] < 0
                or ("attempt_status" in peer and not (isinstance(peer["attempt_status"], str) and peer["attempt_status"])
                    and not (peer["attempt_status"] is None and peer.get("status_conflict") is True))
                or ("served_model" in peer) != ("model_unconfirmed" in peer)
                or (peer.get("served_model") is not None
                    and (not isinstance(peer["served_model"], str) or not peer["served_model"].strip()))
                or not all(type(peer.get(k)) is bool for k in ("usage_log_error", "usage_ambiguous"))
                or not all(type(peer.get(k, False)) is bool for k in ("response_missing", "plan_conflict", "status_conflict", "model_unconfirmed"))
                or not all(analyze._nonnegative_number(peer.get(k)) and int(peer[k]) == peer[k]
                           for k in ("requests", "errors")) or peer["errors"] > peer["requests"]):
            raise SystemExit("基线快照含无效阶段请求记录")
        # 回放时从原始计数和退出状态重新核对，缓存的否定标志不能覆盖相反证据。
        succeeded = peer["requests"] > peer["errors"]
        if peer.get("attempt_status") == "ok" and not succeeded:
            peer["response_missing"] = True
        if "model_unconfirmed" in peer and (succeeded or peer.get("attempt_status") == "ok") and not peer["served_model"]:
            peer["model_unconfirmed"] = True
    # 旧版可能把未标记的诊断题写入成绩。先核验原始声明和摘要，再从可用记录中移出。
    if legacy:
        diagnostics = [k for k, r in ver_map.items() if outcomes.low_trust(r)]
        if diagnostics:
            excluded = [_omission(dict(ver_map.pop(k), arm=arm)) for k in diagnostics]
            snap["excluded"] = [*omitted, *excluded]
            snap["n_excluded"] = len(snap["excluded"])
    return snap, ver_map


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", default=os.path.join(ROOT, "runs"))
    ap.add_argument("--arm", default="std")
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--suite", default=None)
    ap.add_argument("--suite-dir", help="只导出与当前题库指纹匹配的成绩")
    ap.add_argument("--experiment", help="只导出指定实验，旧记录可用 legacy")
    ap.add_argument("--platform", default=None)
    ap.add_argument("--batch", default=None)
    a = ap.parse_args()
    snap = export_snapshot(a.runs, a.arm, a.out, cfg_path=a.config, suite_name=a.suite,
                           platform=a.platform, batch=a.batch, tasks_dir=a.suite_dir, experiment=a.experiment)
    print(f"已导出基线快照：{a.out}（臂 {snap['arm']}，{snap['n_tasks']} 题 / {snap['n_records']} 条，sha={snap['suite_sha256']}）")
    if snap["n_excluded"]:
        print(f"注意：另存有 {snap['n_excluded']} 条未计分记录，相关范围只作诊断。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
