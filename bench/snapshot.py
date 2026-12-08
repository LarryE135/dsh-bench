#!/usr/bin/env python3
"""基线快照：把已跑完的基准臂（如 std / ptc）冻结成轻量 JSON，后续迭代插件臂时无需重跑基准。

用法：
    python bench/snapshot.py --runs runs --arm std --out baselines/std.json [--suite v1-core]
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

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import analyze  # noqa: E402
import suites  # noqa: E402


def export_snapshot(runs_dir, arm, out_path, cfg_path=None, suite_name=None, platform=None, batch=None, tasks_dir=None):
    tasks_dir = tasks_dir or os.path.join(ROOT, "tasks")
    price = analyze.load_price(cfg_path)
    loaded = analyze.load(runs_dir, price, platform=platform)
    if arm not in loaded:
        raise SystemExit(f"在 {runs_dir} 里找不到臂「{arm}」的有效结果（可用：{sorted(loaded)}）")
    recs = analyze.VERSIONED.get(arm) or analyze.versioned_map_from_records(loaded[arm])
    suite_set = suites.load_suite(suite_name, ROOT)["task_set"] if suite_name else None
    batch_of = {}
    mf = os.path.join(ROOT, "manifest", "manifest.jsonl")
    if os.path.exists(mf):
        for l in open(mf, encoding="utf-8"):
            if l.strip():
                t = json.loads(l)
                batch_of[t["task_id"]] = t.get("batch") or "base"
    filtered = {}
    for k, r in recs.items():
        tid = k[0]
        if suite_set is not None and tid not in suite_set:
            continue
        if platform and (r.get("host") or "unknown") != platform:
            continue
        if batch and batch_of.get(tid, "base") != batch:
            continue
        filtered[k] = r
    if not filtered:
        raise SystemExit("过滤后没有任何可导出的基准记录")

    cfg = json.load(open(cfg_path, encoding="utf-8")) if cfg_path and os.path.exists(cfg_path) else {}

    tids = sorted({k[0] for k in filtered})
    hosts = sorted({r.get("host") or "unknown" for r in filtered.values()})
    compact = []
    for (tid, sha, rep), r in sorted(filtered.items(), key=lambda kv: (kv[0][0], kv[0][1] or "", kv[0][2])):
        compact.append({
            "arm": arm,
            "task_id": tid,
            "task_sha": sha,
            "model": r.get("model"),
            "cluster": r.get("cluster"),
            "rep": rep,
            "rid": r.get("rid"),
            "dimension": r.get("dimension"),
            "source": r.get("source"),
            "stratum": r.get("stratum"),
            "role": r.get("role"),
            "status": r.get("status"),
            "wall_s": r.get("wall_s", 0.0),
            "graded": r.get("graded", True),
            "pass": bool(r.get("pass")),
            "frac": r.get("frac", 0.0),
            "detail": r.get("detail") or {},
            "host": r.get("host") or "unknown",
            "ts": r.get("ts", 0.0),
            "usage": r.get("usage") or {},
            "usage_missing": bool(r.get("usage_missing", False)),
        })

    versions = sorted({(r["task_id"], r["task_sha"] or "") for r in compact})
    digest = hashlib.sha256(json.dumps(versions, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
    models = {r["model"] for r in compact}
    if len(models - {None}) > 1:
        raise SystemExit("无法冻结包含多个模型的基准臂")
    snap = {
        "schema_version": 1,
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "arm": arm,
        "suite": suite_name,
        "suite_sha256": digest,
        "n_tasks": len(tids),
        "n_records": len(compact),
        "hosts": hosts,
        "dsh_version": analyze.measured_dsh_version(runs_dir),
        "llm_provider": cfg.get("llm_provider"),
        "model": next(iter(models)) if len(models) == 1 else None,
        "model_version_expected": cfg.get("model_version_expected"),
        "currency": analyze.CUR,
        "pricing": price,
        "records": compact,
    }
    os.makedirs(os.path.dirname(os.path.abspath(out_path)) or ".", exist_ok=True)
    tmp = out_path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    os.replace(tmp, out_path)
    return snap


def load_snapshot(path):
    snap = json.load(open(path, encoding="utf-8"))
    if snap.get("schema_version") != 1 or not isinstance(snap.get("records"), list):
        raise SystemExit(f"基线快照格式不合法：{path}")
    arm_map = {}
    for r in snap["records"]:
        arm_map[(r["task_id"], r["rep"])] = r
    return snap, arm_map


def load_snapshot_versioned(path, expected_arm=None):
    """按 (task_id, task_sha, rep) 加载快照记录，保留完整题目指纹。"""
    snap = json.load(open(path, encoding="utf-8"))
    if snap.get("schema_version") != 1 or not isinstance(snap.get("records"), list):
        raise SystemExit(f"基线快照格式不合法：{path}")
    if expected_arm is not None and snap.get("arm") != expected_arm:
        raise SystemExit(f"基线快照属于 {snap.get('arm')}，期望 {expected_arm}")
    ver_map = {}
    for r in snap["records"]:
        if expected_arm is not None and r.get("arm", expected_arm) != expected_arm:
            raise SystemExit(f"基线快照中的记录属于 {r.get('arm')}，期望 {expected_arm}")
        ver_map[(r["task_id"], analyze.task_version(r), r["rep"])] = r
    return snap, ver_map


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--runs", default=os.path.join(ROOT, "runs"))
    ap.add_argument("--arm", default="std")
    ap.add_argument("--out", required=True)
    ap.add_argument("--config", default=os.path.join(ROOT, "config.json"))
    ap.add_argument("--suite", default=None)
    ap.add_argument("--platform", default=None)
    ap.add_argument("--batch", default=None)
    a = ap.parse_args()
    snap = export_snapshot(a.runs, a.arm, a.out, cfg_path=a.config, suite_name=a.suite,
                           platform=a.platform, batch=a.batch)
    print(f"已导出基线快照：{a.out}（臂 {snap['arm']}，{snap['n_tasks']} 题 / {snap['n_records']} 条，sha={snap['suite_sha256']}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
