#!/usr/bin/env python3
"""汇总与统计检验：把各臂的判分结果和记账代理日志合起来，输出对比报告（Markdown）。

用法：python analyze.py --runs runs --base std --margin 5
只用标准库。核心思路（通俗版见 docs/design.md 第 4 节）：
  * 配对：同一道题在两个臂上比，题目难易的差异被抵消，只剩“插件带来的差别”。
  * 正确率差 Δ：先把每题的多次重复取平均，再对“题”做 10000 次 bootstrap 重抽样，得到 95% 置信区间。
  * 非劣效：如果 Δ 的 95% 区间下限 > −margin（默认 −5 分），就判“正确率不比标准差”。
  * McNemar 精确检验：只看“一边对一边错”的配对（同题同第几次），检验两边是否有系统性差别。
  * 省钱：token/费用比值（臂 ÷ 标准）同样用按题 bootstrap 给区间。
"""
import argparse, glob, json, math, os, random, sys
from collections import Counter, defaultdict

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import events as _events, external_suite, integrity, provenance, sample_size, suites  # noqa: E402

ROOT = os.path.dirname(HERE)
MIN_CLUSTERS = 2

PRICE_DEFAULT = {"cache_hit": 0.04, "cache_miss": 2.0, "output": 8.0}  # 元/百万 tokens（deepseek-flash 高峰价）
PRICE_REQUIRED = ("cache_hit", "cache_miss", "output")
CUR = "¥"
PRICE_NOTE = None  # 报告头说明价表与汇率来源（审计 S-12）


def measured_dsh_version(runs_dir):
    try:
        with open(os.path.join(runs_dir, "_setup", "setup.json"), encoding="utf-8") as setup:
            return json.load(setup).get("dsh_version") or None
    except FileNotFoundError:
        return None


def load_price(path):
    """读 config 里的价表。币种只认 CNY / USD，且必须与价表类型一致（审计 S-12）：
      - CNY + pricing_cny_per_mtok：直接用；
      - CNY + pricing_usd_per_mtok：必须给 fx_usd_cny，按它换算成人民币；
      - USD + pricing_usd_per_mtok：直接用（不换算）；
      - USD + 只有 pricing_cny_per_mtok 或没有价表：报错（默认价表是人民币价，不能标成 $）；
      - 价表缺 cache_hit / cache_miss / output 任一键：报错。"""
    global CUR, PRICE_NOTE
    CUR = "¥"
    PRICE_NOTE = "价表：内置默认（元/百万 tokens）"
    p = dict(PRICE_DEFAULT)
    if not (path and os.path.exists(path)):
        return p
    c = json.load(open(path, encoding="utf-8"))
    cur = str(c.get("currency") or "CNY").upper()
    if cur not in ("CNY", "USD"):
        raise SystemExit(f"config 的 currency={c.get('currency')!r} 不支持：只能是 CNY 或 USD")
    cny, usd = c.get("pricing_cny_per_mtok"), c.get("pricing_usd_per_mtok")
    if cur == "CNY":
        if cny:
            tbl, PRICE_NOTE = cny, "价表：pricing_cny_per_mtok（元/百万 tokens）"
        elif usd:
            if c.get("fx_usd_cny") is None:
                raise SystemExit("currency=CNY 但只给了 pricing_usd_per_mtok：请写 fx_usd_cny（美元兑人民币汇率），"
                                 "或改用 pricing_cny_per_mtok，或把 currency 改成 USD")
            fx = float(c["fx_usd_cny"])
            if not (math.isfinite(fx) and fx > 0):
                raise SystemExit(f"fx_usd_cny={c['fx_usd_cny']!r} 不是正数")
            tbl = {k: (v * fx if isinstance(v, (int, float)) and not isinstance(v, bool) else v) for k, v in usd.items()}
            PRICE_NOTE = f"价表：pricing_usd_per_mtok × fx_usd_cny={fx:g}（config 给定）换算为元/百万 tokens"
        else:
            tbl = None
    else:
        if not usd:
            raise SystemExit("currency=USD 但没有 pricing_usd_per_mtok：内置默认价表与 pricing_cny_per_mtok 都是人民币价，"
                             "不能标成 $。请补 pricing_usd_per_mtok，或把 currency 改成 CNY")
        tbl, PRICE_NOTE = usd, "价表：pricing_usd_per_mtok（美元/百万 tokens，未换算）"
        CUR = "$"
    if tbl:
        p = {k: v for k, v in tbl.items() if not str(k).startswith("_")}
        missing = [k for k in PRICE_REQUIRED if not _is_tok_num(p.get(k))]
        if missing:
            raise SystemExit(f"价表缺少或不是非负数的键：{', '.join(missing)}（需要 {', '.join(PRICE_REQUIRED)}）")
    return p


EXCLUDED = []
BLOCKED = {}
SUPERSEDED = {}  # arm -> 被较新的「排除类」记录覆盖掉的旧有效成绩条数（审计 S-11）
_SEEN = {}  # 去重用 (arm, task, task_sha, rep) -> 最新记录
VERSIONED = {}  # arm -> {(task_id, task_sha, rep): rec}，完整保留不同题目版本
INPUT_TOKEN_FIELDS = ("hit", "miss", "write_5m", "write_1h")
TOKEN_FIELDS = (*INPUT_TOKEN_FIELDS, "out")
CACHE_WRITE_FIELDS = (("write_5m", "ephemeral_5m_input_tokens"), ("write_1h", "ephemeral_1h_input_tokens"))


def _is_tok_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def is_usable(r):
    """这条成绩能不能进统计：自检拦下 / 演练 / 未判分 / 疑似偷看 / 判分器报错 / pass 缺失都不算。
    analyze、scorecard 的 --pre、sample_size 的 --pre 共用这一口径（审计 S-11 / S-16）。"""
    return not (r.get("status") in ("leak_blocked", "dry") or r.get("graded") is False
                or r.get("leak_suspect") or "grader_error" in (r.get("detail") or {})
                or r.get("pass") is None)


def pre_pass_rates(paths, arm=None):
    """读预跑成绩（scorecard / sample_size 的 --pre 共用，审计 S-16）：
    按 is_usable 过滤（自检拦下 / 判分器报错 / 未判分 / pass 缺失不算），同一 (题, 指纹, 第几遍) 只取最新一条；
    同一道题有多个指纹时只用最新的那个版本。返回 {task_id: (task_sha, [pass...])}。"""
    latest = {}
    for fp in paths:
        for r in integrity.iter_jsonl(fp):  # 截断在多字节字符中间的末行 / 坏行跳过，不崩
            if "task_id" not in r or (arm and r.get("arm") not in (None, arm)):
                continue
            key = (r["task_id"], task_version(r), r.get("rep"))
            if key in latest and float(r.get("ts") or 0) < float(latest[key].get("ts") or 0):
                continue
            latest[key] = r
    by_task = defaultdict(lambda: defaultdict(list))
    newest = {}
    for (tid, sha, _), r in latest.items():
        newest[(tid, sha)] = max(newest.get((tid, sha), 0.0), float(r.get("ts") or 0))
        if is_usable(r):
            by_task[tid][sha].append(bool(r["pass"]))
    out = {}
    for tid, versions in by_task.items():
        sha = max(versions, key=lambda v: newest.get((tid, v), 0.0))
        out[tid] = (sha, versions[sha])
    return out


def task_version(r):
    """返回单条记录对应的题目指纹版本（无指纹旧记录返回 None）。"""
    if not isinstance(r, dict):
        return None
    sha = r.get("task_sha")
    return str(sha) if sha else None


def usage_token_counts(u):
    """返回计价用的 token 分类。请求必须同时包含完整输入和输出字段。"""
    if not isinstance(u, dict):
        return None
    # OpenAI / DeepSeek 协议：completion_tokens + (prompt_cache_hit/miss_tokens 或 prompt_tokens)
    if _is_tok_num(u.get("completion_tokens")):
        out = float(u["completion_tokens"])
        has_hit = _is_tok_num(u.get("prompt_cache_hit_tokens"))
        has_miss = _is_tok_num(u.get("prompt_cache_miss_tokens"))
        if has_hit and has_miss:
            return {"hit": float(u["prompt_cache_hit_tokens"]), "miss": float(u["prompt_cache_miss_tokens"]), "out": out}
        if _is_tok_num(u.get("prompt_tokens")):
            total = float(u["prompt_tokens"])
            hit = float(u.get("prompt_cache_hit_tokens", 0)) if has_hit else 0.0
            if has_miss:
                hit = total - float(u["prompt_cache_miss_tokens"])
            if not 0 <= hit <= total:
                return None
            return {"hit": hit, "miss": total - hit, "out": out}
    # Anthropic Messages 协议：input_tokens + output_tokens（缓存读写字段可选）
    if _is_tok_num(u.get("input_tokens")) and _is_tok_num(u.get("output_tokens")):
        hit = float(u["cache_read_input_tokens"]) if _is_tok_num(u.get("cache_read_input_tokens")) else 0.0
        creation = u.get("cache_creation")
        creation = creation if isinstance(creation, dict) else {}
        writes = {kind: float(creation[key]) if _is_tok_num(creation.get(key)) else 0.0
                  for kind, key in CACHE_WRITE_FIELDS}
        total_writes = u.get("cache_creation_input_tokens")
        if _is_tok_num(total_writes):
            # 早期 Messages 回包只有写入总数，按默认的 5 分钟 TTL 计价。
            writes["write_5m"] += max(0.0, total_writes - sum(writes.values()))
        return {"hit": hit, "miss": float(u["input_tokens"]), "out": float(u["output_tokens"]), **writes}
    return None


def parse_usage_tokens(u):
    """兼容旧调用方，返回 (hit, 非命中输入总量, out) 或 None。"""
    counts = usage_token_counts(u)
    if counts is None:
        return None
    return counts["hit"], sum(counts.get(k, 0) for k in INPUT_TOKEN_FIELDS[1:]), counts["out"]


def token_total(usage):
    return sum(usage.get(k, 0) for k in TOKEN_FIELDS)


def prices_for_tokens(price):
    miss = price["cache_miss"]
    return {"hit": price["cache_hit"], "miss": miss, "out": price["output"],
            "write_5m": price.get("cache_write_5m", miss), "write_1h": price.get("cache_write_1h", miss)}


def reprice_usage(usage, price):
    """按当前统一价表重算单条记录的 usage 费用；若与快照原账面金额不同，在 cost_recorded 保留原值。"""
    if not isinstance(usage, dict):
        return usage
    if not all(_is_tok_num(usage.get(k)) for k in ("hit", "miss", "out")):
        return usage
    if not all(_is_tok_num(usage.get(k, 0)) for k in ("write_5m", "write_1h")):
        return usage
    new_u = dict(usage)
    old_cost = new_u.get("cost")
    new_cost = sum(new_u.get(k, 0) * rate for k, rate in prices_for_tokens(price).items()) / 1e6
    new_nocache = (sum(new_u.get(k, 0) for k in INPUT_TOKEN_FIELDS) * price["cache_miss"]
                   + new_u["out"] * price["output"]) / 1e6
    if _is_tok_num(old_cost) and abs(float(old_cost) - new_cost) > 1e-12:
        new_u.setdefault("cost_recorded", float(old_cost))
    new_u["cost"] = new_cost
    new_u["cost_nocache"] = new_nocache
    return new_u


def reprice_snapshot(snap_meta, snap_recs, price, cur_currency=None):
    """把冻结基线快照按当前统一价表重算，返回 (repriced_recs, diff_note_or_None, recorded_cost_or_None)。"""
    cur_cur = cur_currency or CUR
    snap_price = snap_meta.get("pricing") or {}
    snap_cur = snap_meta.get("currency")
    price_keys = ("cache_hit", "cache_miss", "cache_write_5m", "cache_write_1h", "output")
    snap_price = dict(snap_price)
    price_with_writes = dict(price)
    for k in ("cache_write_5m", "cache_write_1h"):
        snap_price.setdefault(k, snap_price.get("cache_miss"))
        price_with_writes.setdefault(k, price["cache_miss"])
    price_changed = any(snap_price.get(k) is not None and snap_price[k] != price_with_writes.get(k) for k in price_keys)
    cur_changed = bool(snap_cur and cur_cur and snap_cur != cur_cur)

    repriced = {}
    recorded_total = 0.0
    repriced_total = 0.0
    has_recorded = False
    for k, r in snap_recs.items():
        nr = dict(r)
        if not nr.get("usage_missing") and isinstance(nr.get("usage"), dict) and nr["usage"]:
            orig_u = nr["usage"]
            if _is_tok_num(orig_u.get("cost")):
                recorded_total += float(orig_u["cost"])
                has_recorded = True
            nr["usage"] = reprice_usage(orig_u, price)
            if _is_tok_num(nr["usage"].get("cost")):
                repriced_total += float(nr["usage"]["cost"])
        repriced[k] = nr

    note = None
    if price_changed or cur_changed:
        sp_str = "/".join(f"{k}={snap_price.get(k)}" for k in price_keys)
        cp_str = "/".join(f"{k}={price_with_writes.get(k)}" for k in price_keys)
        sc_lbl = snap_cur or "未记录"
        rec_part = (f"（快照原账面总额 {snap_cur or ''}{recorded_total:.4f} → 按当前价表重算为 {cur_cur}{repriced_total:.4f}）"
                    if has_recorded else "")
        note = (f"⚠ 基线快照价表/币种与当前配置不一致（快照：{sc_lbl} [{sp_str}]；当前：{cur_cur} [{cp_str}]），"
                f"已按当前统一价表重算基线费用以保证费用比可比{rec_part}")
    return repriced, note, (round(recorded_total, 4) if (has_recorded and (price_changed or cur_changed)) else None)


def versioned_map_from_records(recs):
    """把 dict（(tid, rep) 或 (tid, sha, rep)）或记录列表统一转换成 {(tid, task_sha, rep): rec}。"""
    out = {}
    vals = recs.values() if isinstance(recs, dict) else recs
    for r in vals:
        k = (r["task_id"], task_version(r), r["rep"])
        prev = out.get(k)
        if prev is not None and float(r.get("ts") or 0) < float(prev.get("ts") or 0):
            continue
        out[k] = r
    return out


def item_clusters(*maps):
    clusters = {}
    for records in maps:
        for (tid, sha, _), row in records.items():
            declared = row.get("cluster")
            if declared:
                key = (tid, sha)
                if key in clusters and clusters[key] != declared:
                    raise ValueError(f"同一题目版本的题簇不一致：{tid}")
                clusters[key] = declared
    return clusters


def compatible_items(*maps):
    """Return items with one shared scoring criterion across all repeats and arms."""
    criteria = []
    for rows in maps:
        by_item = defaultdict(set)
        for (tid, sha, _), row in rows.items():
            by_item[(tid, sha)].add(provenance.grading_key(row))
        criteria.append(by_item)
    shared = set.intersection(*(set(by_item) for by_item in criteria)) if criteria else set()
    return {k for k in shared if len(criteria[0][k]) == 1 and all(m[k] == criteria[0][k] for m in criteria)}


def paired_clusters(common, *maps):
    declared = item_clusters(*maps)
    return {key: declared.get(key, suites.cluster_of(key[0])) for key in common}


def read_config(path):
    if not path or not os.path.isfile(path):
        return {}
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def report_scope(config=None, tasks_dir=None, suite=None, batch=None, platform=None, only=None):
    """Apply the same task and fingerprint selection to reports, snapshots and interim checks."""
    cfg = read_config(config)
    selected = suites.load_suite(suite)["task_set"] if suite else None
    if only is not None:
        selected = set(only) if selected is None else selected & set(only)
    tasks_dir = tasks_dir or cfg.get("suite_dir")
    tasks = {}
    if tasks_dir:
        tasks_dir = os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(config)) if config else ROOT,
                                                 os.path.expanduser(tasks_dir)))
        for task in external_suite.load_tasks_from_dir(tasks_dir, grader_cmd=cfg.get("external_grader_cmd")):
            sha, accepted = external_suite.grading_fingerprints(task, task["_task_dir"])
            tasks[task["task_id"]] = (sha, accepted, task.get("batch") or "base")
    batches = {}
    if batch and not tasks_dir:
        with open(os.path.join(ROOT, "manifest", "manifest.jsonl"), encoding="utf-8") as f:
            for line in f:
                row = json.loads(line)
                batches[row["task_id"]] = row.get("batch") or "base"

    def match(row):
        tid = row.get("task_id")
        if (selected is not None and tid not in selected) or (platform and (row.get("host") or "unknown") != platform):
            return None
        if tasks_dir:
            task = tasks.get(tid)
            if not task or task_version(row) not in task[1] or (batch and task[2] != batch):
                return None
            return dict(row, task_sha=task[0])
        if batch and batches.get(tid, "base") != batch:
            return None
        return row

    return match


def scope_records(records, scope):
    return versioned_map_from_records(row for r in records.values() if (row := scope(r)) is not None)


def check_baseline_environment(current, baseline):
    current_ids = {(r.get("experiment") or {}).get("environment_id") for m in current.values() for r in m.values()} - {None}
    baseline_ids = {(r.get("experiment") or {}).get("environment_id") for r in baseline.values()} - {None}
    if current_ids and baseline_ids and current_ids != baseline_ids:
        raise SystemExit("基线快照与当前记录的实验环境不同（供应商、运行时或公共设置），请为当前环境冻结基线。")


def pair_versioned(VA, VB):
    """按 (task_id, task_sha) 严格配对两臂记录。
    返回 (common_keys, sha_mismatches, n_only_a, n_only_b)：
      - common_keys: 排序后的共同 (task_id, task_sha) 列表
      - sha_mismatches: 同题号但指纹不一致（或一侧缺指纹）导致未能配对的详情列表
    """
    keys_a = {(t, s) for t, s, _ in VA}
    keys_b = {(t, s) for t, s, _ in VB}
    common = sorted(compatible_items(VA, VB), key=lambda x: (x[0], x[1] or ""))
    tids_a = defaultdict(set)
    tids_b = defaultdict(set)
    for t, s in keys_a:
        tids_a[t].add(s)
    for t, s in keys_b:
        tids_b[t].add(s)
    sha_mismatches = []
    for t in sorted(set(tids_a) & set(tids_b)):
        shared = tids_a[t] & tids_b[t]
        if (tids_a[t] - shared) or (tids_b[t] - shared):
            sha_mismatches.append({
                "task_id": t,
                "arm_shas": sorted(s or "<无指纹>" for s in tids_a[t]),
                "base_shas": sorted(s or "<无指纹>" for s in tids_b[t]),
                "paired_shas": sorted(s or "<无指纹>" for s in shared),
            })
    return common, sha_mismatches, len(keys_a - keys_b), len(keys_b - keys_a)


def load(runs, price, platform=None, scope=None, experiment=None, baseline_arm=None):
    EXCLUDED.clear()
    BLOCKED.clear()
    _SEEN.clear()
    VERSIONED.clear()
    res = defaultdict(dict)  # arm -> (task, rep) -> rec（兼容旧接口）
    latest_plain = {}  # (arm, task, rep) -> rec
    candidates = []
    for p in sorted(glob.glob(os.path.join(runs, "results_*.jsonl"))):
        for r in integrity.iter_jsonl(p):  # 截断在多字节字符中间的末行 / 坏行跳过，不崩
            if platform and (r.get("host") or "unknown") != platform:
                continue
            r = scope(r) if scope is not None else r
            if r is not None:
                candidates.append(r)
    live = [r for r in candidates if r.get("arm") != baseline_arm] if baseline_arm else candidates
    selected = provenance.select_experiment(live, experiment)
    if experiment and live and not any(provenance.experiment_id(r) == selected for r in live):
        raise SystemExit(f"在当前筛选范围找不到实验 {selected}")
    # 审计 S-11：先按 (臂, 题, 指纹, 第几遍) 取最新一条，再判断是否排除。
    # 反过来做的话，较新的 leak_blocked / grader_error / dry 记录被排除后，较旧的有效成绩会顶上来继续计分。
    SUPERSEDED.clear()
    for r in live:
        if provenance.experiment_id(r) != selected:
            continue
        vkey = (r["arm"], r["task_id"], task_version(r), r["rep"])
        prev = _SEEN.get(vkey)
        if prev is not None and float(r.get("ts") or 0) < float(prev.get("ts") or 0):
            continue
        _SEEN[vkey] = r
    for vkey, r in _SEEN.items():
        if not is_usable(r):
            EXCLUDED.append(r)
            BLOCKED[r["arm"]] = BLOCKED.get(r["arm"], 0) + 1
            if any(is_usable(o) and o is not r and (o["arm"], o["task_id"], task_version(o), o["rep"]) == vkey
                   for o in live if provenance.experiment_id(o) == selected):
                SUPERSEDED[r["arm"]] = SUPERSEDED.get(r["arm"], 0) + 1
            continue
        sha = vkey[2]
        VERSIONED.setdefault(r["arm"], {})[(r["task_id"], sha, r["rep"])] = r
        pkey = (r["arm"], r["task_id"], r["rep"])
        if pkey not in latest_plain or float(r.get("ts") or 0) >= float(latest_plain[pkey].get("ts") or 0):
            latest_plain[pkey] = r
            res[r["arm"]][(r["task_id"], r["rep"])] = r
    use = defaultdict(lambda: defaultdict(float))  # tag -> metric
    req_seq = defaultdict(list)  # tag -> [(ts, prompt_tok, dur_s)]
    for p in glob.glob(os.path.join(runs, "usage_*.jsonl")):
        for u in integrity.iter_jsonl(p):  # usage 日志同样可能被杀在半行
            if not u.get("tag"):
                continue
            m = use[u["tag"]]
            dur = float(u.get("dur_s") or 0.0)
            m["requests"] += 1
            m["api_s"] += dur
            m["tool_calls"] += u.get("tool_calls", 0) or 0
            # 按协议核对计价所需的完整输入+输出 token 字段；缺任一侧（如只有输入缺输出）时保留请求/耗时，但记为缺账
            # 只读上游原样回的顶层字段；代理推导的 derived.prompt_cache_miss_tokens（审计 R-21）只是给外部脚本的参考值，
            # 不当上游值计价——这里的 usage_token_counts 已经能从 prompt_tokens − 命中 算出同一个数
            counts = usage_token_counts(u)
            st_code = u.get("status")
            is_ok_http = (st_code is None) or (isinstance(st_code, (int, float)) and not isinstance(st_code, bool) and 200 <= int(st_code) < 300)
            incomplete = bool(u.get("incomplete"))  # 审计 R-01：上游中途断开，上游多半已计费、但 token 没收全
            if incomplete or not is_ok_http:
                m["upstream_errors"] += 1
            if incomplete:
                m["incomplete_requests"] += 1
            if counts is not None:
                m["usage_ok_requests"] += 1
                for k, v in counts.items():
                    m[k] += v
                m["reasoning"] += u.get("reasoning_tokens", 0) or 0
                prompt = sum(counts.get(k, 0) for k in INPUT_TOKEN_FIELDS)
                req_seq[u["tag"]].append((float(u.get("ts") or 0.0), prompt, dur))
            if incomplete or (counts is None and is_ok_http):
                # 中途断开的请求即使带了部分 usage 也算缺账：费用只是下限，整条运行从费用比与成本图剔除
                m["usage_missing_requests"] += 1
    for tag, seq in req_seq.items():
        seq.sort(key=lambda x: x[0])
        prompts = [x[1] for x in seq]
        m = use[tag]
        m["first_prompt"] = prompts[0] if prompts else 0.0
        m["peak_prompt"] = max(prompts) if prompts else 0.0
        # 代理侧可观测的早压缩代理信号：单次运行内 prompt token 突然回落 >25%（且前值 >= 8k）
        comp = 0
        for prev, cur in zip(prompts, prompts[1:]):
            if prev >= 8000 and cur < prev * 0.75:
                comp += 1
        m["compactions"] = float(comp)
    for arm, vmap in VERSIONED.items():
        for r in vmap.values():
            u = use.get(r.get("tag"))
            # 代理没记到完整 token（含 2xx 缺输出/输入字段）≠ 花了 0 元：保留 requests/api_s，但标记 usage_missing 从费用比与成本图剔除
            r["usage"] = reprice_usage(u, price) if u else {}
            r["usage_missing"] = (u is None) or (u.get("usage_ok_requests", 0) == 0) or (u.get("usage_missing_requests", 0) > 0)
            # v1.3：旧版结果记录（v1.1/v1.2）里没有 tool_stats 时，若 _logs/<rid>/ 还在则自动补算一次
            ev = r.get("events")
            if (not isinstance(ev, dict) or "event_read_errors" not in ev or ev["event_read_errors"]) and r.get("rid"):
                ldir = os.path.join(runs, "_logs", str(r["rid"]))
                evp = os.path.join(ldir, "events.jsonl")
                sdir = os.path.join(ldir, "session")
                if os.path.isfile(evp) or os.path.isdir(sdir):
                    merged = dict(ev) if isinstance(ev, dict) else {}
                    merged.update(_events.summarize_run(evp, sdir))
                    r["events"] = merged
    return res


def per_item(recs, key):
    d = defaultdict(list)
    for k, r in recs.items():
        item_k = (k[0], k[1]) if len(k) == 3 else k[0]
        d[item_k].append(key(r))
    return {t: sum(v) / len(v) for t, v in d.items()}


CONF = 0.95


def bootstrap(items, stat, n=10000, seed=20261103):
    rng = random.Random(seed); vals = []
    for _ in range(n):
        s = [items[rng.randrange(len(items))] for _ in items]
        try:
            vals.append(stat(s))
        except ZeroDivisionError:
            pass
    if not vals:
        return float('nan'), float('nan')  # 例如没有 token 记录（代理没开）
    q = (1 - CONF) / 2
    vals.sort(); return vals[int(q * len(vals))], vals[int((1 - q) * len(vals)) - 1]


def bootstrap_clusters(clusters, n=10000, seed=20261103):
    """簇级配对 bootstrap（原审计 P1-15）：按独立题面簇整簇重抽，保持按题加权的点估计口径。
    clusters: list of [(pa, pb), ...]（每簇包含该簇下全部配对题）。"""
    if not clusters:
        return float("nan"), float("nan")
    # 预先把每簇压成 (sum_diff, count)，大幅加速 10000 次重抽
    agg = [(sum(a - b for a, b in c), len(c)) for c in clusters if c]
    if len(agg) < MIN_CLUSTERS:
        return float("nan"), float("nan")
    rng = random.Random(seed); vals = []; k = len(agg)
    for _ in range(n):
        sd = 0.0; cnt = 0
        for _ in range(k):
            d_c, n_c = agg[rng.randrange(k)]
            sd += d_c; cnt += n_c
        if cnt:
            vals.append(sd / cnt * 100.0)
    if not vals:
        return float("nan"), float("nan")
    q = (1 - CONF) / 2
    vals.sort(); return vals[int(q * len(vals))], vals[int((1 - q) * len(vals)) - 1]


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return s[idx]


def active_wall(r):
    """一条记录里 DSH 真正在跑的总时间：各次尝试之和（含供应商重试前失败的那几次），不含排队与退避。"""
    aw = r.get("attempts_wall_s")
    if isinstance(aw, list) and aw and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in aw):
        return float(sum(aw))
    return float(r.get("wall_s") or 0.0)


def diagnostics(recs):
    """从代理、运行日志与事件流计算插件级诊断指标（轮次、工具密度、首轮/峰值上下文、API vs 本地工具耗时、
    代理早压缩信号，以及 v1.3 事件级工具耗时、裁切返工率与真实压缩事件）。"""
    rs = list(recs.values())
    with_req = [r for r in rs if (r.get("usage") or {}).get("requests", 0) > 0]
    with_u = [r for r in rs if not r.get("usage_missing") and r.get("usage")]
    turns = [r["usage"].get("requests", 0.0) for r in with_req]
    tools = [r["usage"].get("tool_calls", 0.0) for r in with_req]
    first_p = [r["usage"].get("first_prompt", 0.0) for r in with_u if r["usage"].get("first_prompt", 0.0) > 0]
    peak_p = [r["usage"].get("peak_prompt", 0.0) for r in with_u if r["usage"].get("peak_prompt", 0.0) > 0]
    api_list = [r["usage"].get("api_s", 0.0) for r in with_req if r["usage"].get("api_s", 0.0) > 0]
    # 审计 R-03：wall_s 现在只含最后一次真正跑 DSH 的时间；同一记账 tag 下 API 耗时却含了供应商重试前几次尝试的请求。
    # 本地工具耗时 = 各次尝试的 DSH 运行时间之和（attempts_wall_s，旧记录退回 wall_s）− API 耗时；
    # 熔断排队 queue_s 与供应商退避 backoff_s 不是 agent 在干活，单独列出、不算进本地工具耗时。
    local_list = [max(0.0, active_wall(r) - r["usage"].get("api_s", 0.0))
                  for r in with_req if r["usage"].get("api_s", 0.0) > 0]
    wall_with_api = sum(active_wall(r) for r in with_req if r["usage"].get("api_s", 0.0) > 0)
    queue_s = sum(float(r.get("queue_s") or 0.0) for r in rs)
    backoff_s = sum(float(r.get("backoff_s") or 0.0) for r in rs)
    comp_runs = [r for r in with_u if r["usage"].get("compactions", 0) > 0]
    nocomp_runs = [r for r in with_u if r["usage"].get("compactions", 0) == 0]
    tot_turns = sum(turns); tot_tools = sum(tools)

    # v1.3：汇总事件级工具耗时、裁切返工与真实压缩事件
    tool_agg = {}
    ev_tool_calls = 0
    ev_tool_dur_ms = 0.0
    ev_tool_errors = 0
    pruned_count = 0
    pruned_chars = 0
    pruned_tokens = 0
    reread_after_prune = 0
    real_comp_events = 0
    real_comp_dur_s = 0.0
    real_comp_runs = []
    llm_retries = 0
    event_read_errors = Counter()
    for r in rs:
        ev = r.get("events") if isinstance(r.get("events"), dict) else {}
        event_read_errors.update((ev.get("event_read_errors") or {}).values())
        ev_tool_calls += int(ev.get("tool_calls_ev") or 0)
        ev_tool_dur_ms += float(ev.get("tool_dur_ms_total") or 0.0)
        ev_tool_errors += int(ev.get("tool_errors") or 0)
        pruned_count += int(ev.get("pruned_count") or 0)
        pruned_chars += int(ev.get("pruned_chars") or 0)
        pruned_tokens += int(ev.get("pruned_tokens") or 0)
        reread_after_prune += int(ev.get("reread_after_prune") or 0)
        rc = int(ev.get("compaction_events") or 0)
        real_comp_events += rc
        real_comp_dur_s += float(ev.get("compaction_dur_s") or 0.0)
        if rc > 0:
            real_comp_runs.append(r)
        llm_retries += int(ev.get("llm_retries") or 0)
        for tname, ts in (ev.get("tool_stats") or {}).items():
            if not isinstance(ts, dict):
                continue
            cur = tool_agg.setdefault(tname, {"calls": 0, "dur_ms": 0.0, "errors": 0, "pruned": 0})
            cur["calls"] += int(ts.get("calls") or 0)
            cur["dur_ms"] += float(ts.get("dur_ms") or 0.0)
            cur["errors"] += int(ts.get("errors") or 0)
            cur["pruned"] += int(ts.get("pruned") or 0)

    n_runs = max(len(rs), 1)
    tool_stats = {
        k: {
            "calls": v["calls"],
            "calls_per_run": round(v["calls"] / n_runs, 2),
            "dur_ms": round(v["dur_ms"], 2),
            "dur_s": round(v["dur_ms"] / 1000.0, 3),
            "avg_ms": round(v["dur_ms"] / max(v["calls"], 1), 2),
            "errors": v["errors"],
            "pruned": v["pruned"],
        }
        for k, v in sorted(tool_agg.items(), key=lambda kv: (-kv[1]["dur_ms"], -kv[1]["calls"], kv[0]))
    }

    return {
        "n_runs": len(rs),
        "n_with_u": len(with_u),
        "turns_p50": pct(turns, 0.5), "turns_p90": pct(turns, 0.9),
        "tools_p50": pct(tools, 0.5), "tools_p90": pct(tools, 0.9),
        "tools_per_turn": tot_tools / max(tot_turns, 1e-9),
        "first_p50": pct(first_p, 0.5), "peak_p50": pct(peak_p, 0.5), "peak_p90": pct(peak_p, 0.9),
        "comp_n": len(comp_runs),
        "comp_rate": len(comp_runs) / max(len(with_u), 1),
        "comp_acc": sum(r["pass"] for r in comp_runs) / max(len(comp_runs), 1) if comp_runs else None,
        "nocomp_acc": sum(r["pass"] for r in nocomp_runs) / max(len(nocomp_runs), 1) if nocomp_runs else None,
        "api_h": sum(api_list) / 3600.0,
        "local_h": sum(local_list) / 3600.0,
        "local_share": sum(local_list) / max(wall_with_api, 1e-9) if wall_with_api > 0 else 0.0,
        "queue_h": queue_s / 3600.0,
        "backoff_h": backoff_s / 3600.0,
        "local_p50": pct(local_list, 0.5),
        "has_api_timing": bool(api_list),
        # v1.3 事件级归因
        "ev_tool_calls": ev_tool_calls,
        "ev_tool_dur_s": round(ev_tool_dur_ms / 1000.0, 3),
        "ev_tool_errors": ev_tool_errors,
        "pruned_count": pruned_count,
        "pruned_chars": pruned_chars,
        "pruned_tokens": pruned_tokens,
        "reread_after_prune": reread_after_prune,
        "reread_rate": (reread_after_prune / pruned_count) if pruned_count > 0 else 0.0,
        "real_comp_events": real_comp_events,
        "real_comp_runs": len(real_comp_runs),
        "real_comp_acc": (sum(r["pass"] for r in real_comp_runs) / len(real_comp_runs)) if real_comp_runs else None,
        "real_comp_dur_s": round(real_comp_dur_s, 2),
        "llm_retries": llm_retries,
        "event_read_errors": dict(event_read_errors),
        "tool_stats": tool_stats,
        "has_event_tools": bool(ev_tool_calls or pruned_count or real_comp_events or llm_retries),
    }


EVENT_DIAG_KEYS = ("ev_tool_calls", "ev_tool_dur_s", "ev_tool_errors", "pruned_count", "pruned_chars", "pruned_tokens",
                   "reread_after_prune", "reread_rate", "real_comp_events", "real_comp_runs", "real_comp_acc",
                   "real_comp_dur_s", "llm_retries")


def mark_events_unavailable(dg):
    """快照没存 events 时，把事件级字段置空并打标，报告显示「快照未保存」而不是 0（审计 S-02）。"""
    out = dict(dg)
    for k in EVENT_DIAG_KEYS:
        out[k] = None
    out["tool_stats"] = {}
    out["events_unavailable"] = True
    out["has_event_tools"] = False
    return out


def build_disagreement_rows(res, base_name):
    """提取各臂相对基准臂有分歧的逐题结构化诊断列表（按 (task_id, task_sha) 严格配对，供 disagreements.md 与 report.html 共享）。"""
    VB = versioned_map_from_records(res.get(base_name) or {})
    out = {}
    for arm in sorted(res):
        if arm == base_name:
            continue
        VA = versioned_map_from_records(res[arm])
        common, _, _, _ = pair_versioned(VA, VB)
        rows = []
        declared = item_clusters(VA, VB)
        for tid, sha in common:
            ars = [v for (t, s, _), v in VA.items() if t == tid and s == sha]
            brs = [v for (t, s, _), v in VB.items() if t == tid and s == sha]
            pa = sum(r["pass"] for r in ars) / len(ars)
            pb = sum(r["pass"] for r in brs) / len(brs)
            if abs(pa - pb) < 1e-9:
                continue
            dim = ars[0].get("dimension", "?")
            aturn = sum(r["usage"].get("requests", 0) for r in ars) / len(ars)
            bturn = sum(r["usage"].get("requests", 0) for r in brs) / len(brs)
            apeak = max((r["usage"].get("peak_prompt", 0) for r in ars), default=0)
            bpeak = max((r["usage"].get("peak_prompt", 0) for r in brs), default=0)
            apruned = sum(int((r.get("events") or {}).get("pruned_count") or 0) for r in ars)
            bpruned = sum(int((r.get("events") or {}).get("pruned_count") or 0) for r in brs)
            areread = sum(int((r.get("events") or {}).get("reread_after_prune") or 0) for r in ars)
            breread = sum(int((r.get("events") or {}).get("reread_after_prune") or 0) for r in brs)
            acomp = sum(int((r.get("events") or {}).get("compaction_events") or 0) for r in ars)
            bcomp = sum(int((r.get("events") or {}).get("compaction_events") or 0) for r in brs)
            fail_a = next((r for r in ars if not r["pass"]), None)
            fail_b = next((r for r in brs if not r["pass"]), None)
            why = ""
            fail_detail = None
            fail_status = None
            if fail_a and pa < pb:
                fail_status = fail_a.get("status")
                fail_detail = fail_a.get("detail") or {}
                why = f"{arm} 失败：{fail_status} " + json.dumps(fail_detail, ensure_ascii=False)[:120]
            elif fail_b and pa > pb:
                fail_status = fail_b.get("status")
                fail_detail = fail_b.get("detail") or {}
                why = f"{base_name} 失败：{fail_status} " + json.dumps(fail_detail, ensure_ascii=False)[:120]
            rows.append({
                "arm": arm,
                "base": base_name,
                "task_id": tid,
                "task_sha": sha,
                "cluster": declared.get((tid, sha), suites.cluster_of(tid)),
                "dimension": dim,
                "base_rate": pb,
                "base_ok": round(pb * len(brs)),
                "base_n": len(brs),
                "arm_rate": pa,
                "arm_ok": round(pa * len(ars)),
                "arm_n": len(ars),
                "delta_pp": round((pa - pb) * 100.0, 2),
                "base_turns": round(bturn, 2),
                "arm_turns": round(aturn, 2),
                "base_peak": int(bpeak),
                "arm_peak": int(apeak),
                "base_pruned": bpruned,
                "arm_pruned": apruned,
                "base_reread": breread,
                "arm_reread": areread,
                "base_comp": bcomp,
                "arm_comp": acomp,
                "fail_status": fail_status,
                "fail_detail": fail_detail,
                "why": why,
            })
        rows.sort(key=lambda x: (x["delta_pp"], x["task_id"]))
        out[arm] = {"n_common": len(common), "rows": rows}
    return out


def build_disagreements_md(res, base_name):
    """导出各臂与基准臂有分歧的题（McNemar 不一致对的逐题诊断清单）。"""
    by_arm = build_disagreement_rows(res, base_name)
    lines = [f"# 分歧题诊断（对比基准臂 `{base_name}`）\n"]
    any_row = False
    for arm, info in by_arm.items():
        rows = info["rows"]
        lines.append(f"\n## 臂 `{arm}` vs `{base_name}`（分歧题 {len(rows)} / {info['n_common']}）\n")
        if not rows:
            lines.append("两臂在所有配对题上的正确率完全一致。\n")
            continue
        any_row = True
        lines.append(f"| 题号 | 簇 | 维度 | `{base_name}` | `{arm}` | Δ(分) | 均轮次 ({base_name}/{arm}) | 峰值上下文k ({base_name}/{arm}) | 裁切/返工 ({base_name}/{arm}) | 典型失败原因 |")
        lines.append("|---|---|---|---|---|---:|---|---|---|---|")
        for r in rows:
            safe_why = r["why"].replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| `{r['task_id']}` | `{r['cluster']}` | {r['dimension']} | "
                f"{r['base_rate']*100:.0f}% ({r['base_ok']}/{r['base_n']}) | "
                f"{r['arm_rate']*100:.0f}% ({r['arm_ok']}/{r['arm_n']}) | "
                f"{r['delta_pp']:+.0f} | {r['base_turns']:.1f}/{r['arm_turns']:.1f} | "
                f"{r['base_peak']/1e3:.0f}/{r['arm_peak']/1e3:.0f} | "
                f"{r['base_pruned']}({r['base_reread']})/{r['arm_pruned']}({r['arm_reread']}) | {safe_why} |"
            )
    if not any_row:
        lines.append("\n（当前没有可对比的分歧题。）\n")
    return "\n".join(lines) + "\n"


def mcnemar_exact(b, c):
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c); p = sum(math.comb(n, i) for i in range(k + 1)) / 2 ** n
    return min(1.0, 2 * p)


def summarize(recs):
    n = len(recs); acc = sum(r["pass"] for r in recs.values()) / max(n, 1)
    tot = defaultdict(float)
    usage_ok = 0
    usage_missing = 0
    correct_with_usage = 0
    for r in recs.values():
        u = r.get("usage") or {}
        tot["wall"] += float(r.get("wall_s") or 0.0)
        tot["requests"] += float(u.get("requests") or 0.0)
        tot["tool_calls"] += float(u.get("tool_calls") or 0.0)
        tot["api_s"] += float(u.get("api_s") or 0.0)
        if r.get("usage_missing"):
            usage_missing += 1
        else:
            usage_ok += 1
            if r.get("pass"):
                correct_with_usage += 1
            for k in (*TOKEN_FIELDS, "reasoning", "cost", "cost_nocache"):
                tot[k] += float(u.get(k) or 0.0)
    tot["usage_ok"] = usage_ok
    tot["usage_missing"] = usage_missing
    tot["correct_with_usage"] = correct_with_usage
    return n, acc, tot


def ratio(numerator, denominator):
    return numerator / denominator if denominator > 0 else float("nan")


def _jnum(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


# 审计 S-08：非劣效判定的最小样本门槛。百分位 bootstrap 在 n≈24、两三个簇时区间偏窄，
# 名义 2.5% 的误判率实测可到 4%+；题数或独立簇数不够时只报方向，不下非劣效结论。
MIN_NI_ITEMS = 30
MIN_NI_CLUSTERS = 10

# 下游 #12：运行条件。运行链路会把这些字段写进每条成绩（顶层或 experiment 里，字段名以这里为准读取）。
RUN_CONDITION_KEYS = ("max_parallel", "slots_per_arm", "slot_shards", "reasoning_effort")
REASONING_MISSING = "provider 默认档/未记录"


def _condition_value(row, key):
    for src in (row, row.get("experiment"), row.get("run_conditions"), row.get("concurrency")):
        if isinstance(src, dict) and src.get(key) not in (None, ""):
            return src[key]
    if key == "reasoning_effort":
        # 运行链路（审计 R-19）落盘为 experiment.reasoning_effort（固定档位时才有值）、
        # experiment.reasoning_effort_mode（pinned / provider-default）、experiment.reasoning_effort_label（显示用）。
        # 没固定档位时 reasoning_effort 是 null，但 mode/label 明确记了“provider 默认档”，不能当成未记录。
        exp = row.get("experiment") if isinstance(row.get("experiment"), dict) else {}
        if exp.get("reasoning_effort_label"):
            return exp["reasoning_effort_label"]
        if exp.get("reasoning_effort_mode") == "provider-default":
            return "provider 默认档"
    return None


def run_conditions(res, config=None):
    """汇总各臂运行条件（并发、reasoning 档位）。返回 (按臂的值, 告警列表)。
    运行记录没写时：并发取当前 config 并注明来源；reasoning 显示「provider 默认档/未记录」。"""
    config = config or {}
    stages = config.get("stages") or {}
    cfg_slots = sorted({st.get("slots_per_arm") for st in stages.values()
                        if isinstance(st, dict) and st.get("slots_per_arm") is not None})
    cfg_vals = {"max_parallel": config.get("max_parallel"), "slot_shards": config.get("slot_shards"),
                "slots_per_arm": cfg_slots[0] if len(cfg_slots) == 1 else ("/".join(map(str, cfg_slots)) or None)}
    out, warnings = {}, []
    for arm, rows in sorted(res.items()):
        cond = {}
        for key in RUN_CONDITION_KEYS:
            vals = {str(v) for v in (_condition_value(r, key) for r in rows.values()) if v is not None}
            missing = sum(_condition_value(r, key) is None for r in rows.values())
            if len(vals) > 1:
                warnings.append(f"臂 {arm} 的 {key} 在不同运行记录里不一致（{'、'.join(sorted(vals))}），"
                                "墙钟与工具耗时跨并发量级不可比")
            if vals:
                cond[key] = {"value": "/".join(sorted(vals)),
                             "source": "运行记录" + (f"（{missing} 条未写）" if missing else "")}
            elif key == "reasoning_effort":
                cond[key] = {"value": REASONING_MISSING, "source": "未记录"}
            elif cfg_vals.get(key) is not None:
                cond[key] = {"value": str(cfg_vals[key]), "source": "当前 config（运行记录未写入）"}
            else:
                cond[key] = {"value": "未记录", "source": "未记录"}
        out[arm] = cond
    arms = list(out)
    for key in RUN_CONDITION_KEYS:
        if len({out[a][key]["value"] for a in arms}) > 1:
            warnings.append(f"各臂的 {key} 不同（" + "；".join(f"{a}={out[a][key]['value']}" for a in arms)
                            + "），对比墙钟/本地工具耗时时要考虑这一点")
    return out, warnings


def sign_test_by_item(items):
    """按题聚合的配对符号检验（审计 S-09）：每道题先把各遍取平均，A 高记 b、B 高记 c、相等不计，
    再做精确二项检验（与 McNemar 精确检验同一公式）。同一道题的多遍重复不再当成独立配对。"""
    b = sum(1 for x, y in items if x > y + 1e-12)
    c = sum(1 for x, y in items if y > x + 1e-12)
    return b, c, mcnemar_exact(b, c)


def chance_corrected_accuracy(records, floor):
    """逐条记录做机会校正后再平均（审计 S-10）：(pass_i − f_i)/(1 − f_i)，非选择题 f_i=0 即原样计分。"""
    rows = list(records)
    if not rows:
        return 0.0
    tot = 0.0
    for r in rows:
        f = floor.get(r.get("task_id"), 0.0)
        tot += (float(bool(r["pass"])) - f) / max(1 - f, 1e-9)
    return tot / len(rows)


def json_safe(obj):
    """把 NaN / ±Inf 递归换成 None（审计 S-15）：JSON.parse 不认 NaN，一个 NaN 就让整页 HTML 空白。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v) for v in obj]
    return obj


def dump_json(obj, fp, **kw):
    """写 JSON：先清掉 NaN/Inf，再用 allow_nan=False 兜底。"""
    kw.setdefault("ensure_ascii", False)
    return json.dump(json_safe(obj), fp, allow_nan=False, **kw)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="runs"); ap.add_argument("--base", default="std")
    ap.add_argument("--margin", type=float, default=5.0, help="非劣效界限（百分点）")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--conf", type=float, default=0.95, help="置信水平；期中检查用 0.99")
    ap.add_argument("--platform", default=None, help="只统计某个平台的运行（windows / wsl / linux）")
    ap.add_argument("--batch", default=None, help="只统计某一批题（base / hard2 / plugin_v1）")
    ap.add_argument("--suite", default=None, help="只统计某个套件的题（如 v1-core / quick / plugin-stress / permissive / full）")
    ap.add_argument("--suite-dir", help="只统计指定题库中与当前题目指纹匹配的成绩")
    ap.add_argument("--experiment", help="选择运行记录中的实验标识，旧记录可用 legacy")
    ap.add_argument("--baseline", default=None, help="加载冻结的基线快照 JSON 作为基准臂（见 bench/snapshot.py）")
    ap.add_argument("--disagreements", default=None, help="导出分歧题诊断 Markdown 文件路径")
    ap.add_argument("--json-out", default=None, help="导出结构化汇总 JSON（供 bench/html_report.py 渲染交互式报告）")
    ap.add_argument("--min-items", type=int, default=MIN_NI_ITEMS,
                    help=f"下非劣效结论所需的最少配对题数（默认 {MIN_NI_ITEMS}，不足时只报方向）")
    ap.add_argument("--min-clusters", type=int, default=MIN_NI_CLUSTERS,
                    help=f"下非劣效结论所需的最少独立题簇数（默认 {MIN_NI_CLUSTERS}）")
    a = ap.parse_args()
    global CONF
    if not 0 < a.conf < 1:
        ap.error("--conf 必须在 0 和 1 之间")
    CONF = a.conf
    price = load_price(a.config)
    scope = report_scope(a.config, a.suite_dir, a.suite, a.batch, a.platform)
    load(a.runs, price, scope=scope, experiment=a.experiment, baseline_arm=a.base if a.baseline else None)
    L = []
    res = {arm: dict(vmap) for arm, vmap in VERSIONED.items()}
    baseline_notes = []
    events_unavailable = set()
    baseline_recorded_info = None
    try:
        _bench_ver = open(os.path.join(os.path.dirname(HERE), "VERSION"), encoding="utf-8").read().strip()
    except OSError:
        _bench_ver = "unknown"
    report_data = {
        "meta": {
            "bench_version": _bench_ver,
            "conf": CONF,
            "margin": a.margin,
            "base": a.base,
            "currency": CUR,
            "price_note": PRICE_NOTE,
            "primary_endpoint": "paired_delta_accuracy",
            "min_items": a.min_items,
            "min_clusters": a.min_clusters,
            "run_conditions": {},
            "platform_filter": a.platform,
            "batch_filter": a.batch,
            "suite_filter": a.suite,
            "baseline_notes": baseline_notes,
            "baseline_recorded_cost": None,
            "dsh_version": None,
            "route": None,
            "upstream": None,
            "model": None,
            "model_version_expected": None,
            "hosts": {},
            "warnings": [],
        },
        "health": [],
        "overview": [],
        "net_accuracy": [],
        "paired": [],
        "sha_mismatches": [],
        "grading_mismatches": [],
        "power": None,
        "sensitivity": [],
        "missing": [],
        "diagnostics": {},
        "dimensions": [],
        "disagreements": {},
    }
    if a.baseline:
        import snapshot as _snap
        snap_meta, snap_v = _snap.load_snapshot_versioned(a.baseline, expected_arm=a.base)
        b_arm = a.base
        snap_v = scope_records(snap_v, scope)
        check_baseline_environment(res, snap_v)
        snap_v, price_note, snap_rec_cost = reprice_snapshot(snap_meta, snap_v, price, CUR)
        baseline_notes.append(f"使用冻结基线快照 `{os.path.basename(a.baseline)}` 作为 `{b_arm}`（{len(snap_v)} 条配套记录，创建于 {snap_meta.get('created_at')}，sha={snap_meta.get('suite_sha256')}）")
        if price_note:
            baseline_notes.append(price_note)
        if snap_rec_cost is not None:
            baseline_recorded_info = {
                "arm": b_arm,
                "cost_recorded": snap_rec_cost,
                "currency": snap_meta.get("currency"),
                "pricing": snap_meta.get("pricing"),
            }
            report_data["meta"]["baseline_recorded_cost"] = baseline_recorded_info
        res[b_arm] = snap_v
        # 审计 S-02：旧快照不带 events，基线的工具/裁切/压缩诊断不能显示成 0
        if snap_v and not snap_meta.get("events_saved") and not any(isinstance(r.get("events"), dict) for r in snap_v.values()):
            events_unavailable.add(b_arm)
            baseline_notes.append(f"基线快照未保存事件级数据（旧版快照），`{b_arm}` 的工具耗时、裁切返工与真实压缩列显示为「快照未保存」，不是 0；"
                                  "用新版 snapshot.py 重新冻结即可补上")
        if os.path.exists(a.config):
            _c0 = json.load(open(a.config, encoding="utf-8"))
            if snap_meta.get("model") and _c0.get("model") and snap_meta["model"] != _c0["model"]:
                baseline_notes.append(f"⚠ 基线快照模型（{snap_meta['model']}）与当前 config（{_c0['model']}）不一致")
            if snap_meta.get("dsh_version") and _c0.get("dsh_version_pin") and _c0["dsh_version_pin"] not in str(snap_meta["dsh_version"]):
                baseline_notes.append(f"⚠ 基线快照 DSH 版本（{snap_meta['dsh_version']}）与当前 config（{_c0['dsh_version_pin']}）不一致")
    res = {arm: rows for arm, rows in res.items() if rows}
    excluded = defaultdict(list)
    for row in EXCLUDED:
        if not (a.baseline and row["arm"] == a.base):
            excluded[row["arm"]].append(row)
    models = {r.get("model") for records in res.values() for r in records.values()}
    actual_model = next(iter(models)) if len(models) == 1 else None
    report_data["meta"]["model"] = actual_model
    if len(models - {None}) > 1:
        raise SystemExit(f"结果包含多个模型 {sorted(models - {None})}，请分批生成报告")
    if None in models:
        L.append("> 部分作答未记录模型，无法确认其模型归属。")
    hosts = {arm: sorted({r.get("host") or "unknown" for r in rs.values()}) for arm, rs in res.items()}
    report_data["meta"]["hosts"] = hosts
    L.append(f"# 对比报告（置信水平 {CONF:.0%}）\n")
    for note in baseline_notes:
        L.append(f"> {note}\n")
    live_rows = [r for arm, records in res.items() if not (a.baseline and arm == a.base) for r in records.values()]
    experiment = next((r["experiment"] for r in live_rows if r.get("experiment")), {})
    config = read_config(a.config)
    version = experiment.get("dsh_version") if experiment else measured_dsh_version(a.runs)
    report_data["meta"].update({
        "dsh_version": version, "experiment": experiment.get("id", "legacy"),
        "suite_dir": a.suite_dir or config.get("suite_dir"),
        "route": experiment.get("provider"), "upstream": experiment.get("upstream"),
        "configured_model": config.get("model"), "model_version_expected": experiment.get("model_version_expected"),
    })
    L.append(f"实验：{report_data['meta']['experiment']}；DSH 版本：{version or '未知'}\n")
    if experiment:
        L.append(f"路线：{experiment.get('provider') or '未记录'}（upstream {experiment.get('upstream') or '未记录'}）；模型 {actual_model or '未确认'}\n")
    elif live_rows:
        warning = "旧作答未记录实验归属，上游网关与臂配置未知。"
        report_data["meta"]["warnings"].append(warning)
        L.append(f"> {warning}\n")
    if a.baseline and snap_v and live_rows and bool(experiment) != bool(snap_meta.get("experiment")):
        warning = "当前作答或基线缺少实验归属，无法核对两批作答的运行条件。"
        report_data["meta"]["warnings"].append(warning)
        L.append(f"> {warning}\n")
    L.append("平台：" + "；".join(f"{arm} {'/'.join(h)}" for arm, h in sorted(hosts.items()))
             + ("" if not a.platform else f"（已过滤：只看 {a.platform}）")
             + ("" if not a.batch else f"；题批：{a.batch}")
             + ("" if not a.suite else f"；套件：{a.suite}") + "\n")
    conds, cond_warn = run_conditions(res, config)
    report_data["meta"]["run_conditions"] = conds
    for arm, cond in conds.items():
        L.append(f"运行条件（{arm}）：全局并发 max_parallel={cond['max_parallel']['value']}；"
                 f"每臂槽数 slots_per_arm={cond['slots_per_arm']['value']}；slot_shards={cond['slot_shards']['value']}；"
                 f"reasoning 档位 {cond['reasoning_effort']['value']}"
                 + ("" if all(c["source"] in ("运行记录", "未记录") for c in cond.values())
                    else "（" + "；".join(f"{k} 取自{c['source']}" for k, c in cond.items()
                                         if c["source"] not in ("运行记录", "未记录")) + "）")
                 + "\n")
    for w in cond_warn:
        report_data["meta"]["warnings"].append(w)
        L.append(f"> ⚠ {w}\n")
    # 运行链路新字段（审计 R-05 / R-07）：unverified = 没有 setup 全绿通行证、显式 --unverified 开跑；
    # resampled = 这一格 (题, 遍) 之前的记录被 retry/forget 清掉过几次后重抽
    report_data["meta"]["unverified"] = {}
    report_data["meta"]["resampled"] = {}
    for arm in sorted(res):
        if a.baseline and arm == a.base:
            continue
        rows = list(res[arm].values())
        n_unv = sum(bool(r.get("unverified")) for r in rows)
        res_rows = [int(r.get("resampled") or 0) for r in rows if int(r.get("resampled") or 0) > 0]
        report_data["meta"]["unverified"][arm] = n_unv
        report_data["meta"]["resampled"][arm] = {"rows": len(res_rows), "cleared": sum(res_rows)}
        if n_unv:
            w = (f"臂 {arm} 有 {n_unv}/{len(rows)} 条计分记录是 --unverified 跑的（该实验没有 setup 全绿通行证："
                 "金丝雀 / 预设保真 / 启动探针没过或没跑），运行环境未核实，结论只能作参考")
            report_data["meta"]["warnings"].append(w)
            L.append(f"> ⚠ {w}\n")
        if res_rows:
            w = (f"臂 {arm} 有 {len(res_rows)} 格（题, 遍）是清掉旧记录后重抽的（共清掉 {sum(res_rows)} 次，记录字段 resampled）；"
                 "清掉的若是 timeout/exitN 这类有效失败样本，会系统性抬高正确率")
            report_data["meta"]["warnings"].append(w)
            L.append(f"> ⚠ {w}\n")
    if PRICE_NOTE:
        L.append(f"{PRICE_NOTE}；币种 {CUR}\n")
    for arm, n_sup in sorted(SUPERSEDED.items()):
        if a.baseline and arm == a.base:
            continue
        w = (f"臂 {arm} 有 {n_sup} 条旧的有效成绩被同一 (题, 指纹, 第几遍) 的更新记录（自检拦下/判分器报错/未判分）覆盖，"
             "按最新一条处理，已不再计分")
        report_data["meta"]["warnings"].append(w)
        L.append(f"> ⚠ {w}\n")
    if len({tuple(h) for h in hosts.values()}) > 1 or any(len(h) > 1 for h in hosts.values()):
        _pw = ("各臂的运行平台不一致或混了多个平台。DSH 桌面端（Windows）与 WSL 在编程题上的得分本身就有差距，"
               "混在一起比会把平台差异算成插件差异。请用 --platform 分开出报告。")
        report_data["meta"]["warnings"].append(_pw)
        L.append(f"> ⚠ {_pw}\n")
    L.append("## 运行健康度\n")
    L.append("| 臂 | 正常结束 | 超时 | 非零退出 | 判分器报错 | 疑似偷看答案 | 代理没记到 token | 自检拦下未跑 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for arm in sorted(set(res) | set(excluded)):
        rs = list(res.get(arm, {}).values())
        omitted = excluded[arm]
        hrow = {
            "arm": arm,
            "ok": sum(r["status"] == "ok" for r in rs),
            "timeout": sum(r["status"] == "timeout" for r in rs),
            "exit_nonzero": sum(str(r["status"]).startswith("exit") for r in rs),
            "grader_error": sum("grader_error" in (r.get("detail") or {}) for r in omitted),
            "leak_suspect": sum(bool(r.get("leak_suspect", False)) for r in omitted),
            "usage_missing": sum(bool(r.get("usage_missing", not r["usage"].get("requests"))) for r in rs),
            "blocked": sum(not r.get("leak_suspect") and "grader_error" not in (r.get("detail") or {}) for r in omitted),
        }
        # 上游错误率（审计 R-01）：用量日志里非 2xx 与中途断开（incomplete）的请求
        hrow["upstream_requests"] = int(sum(float((r.get("usage") or {}).get("requests") or 0) for r in rs))
        hrow["upstream_errors"] = int(sum(float((r.get("usage") or {}).get("upstream_errors") or 0) for r in rs))
        hrow["upstream_incomplete"] = int(sum(float((r.get("usage") or {}).get("incomplete_requests") or 0) for r in rs))
        report_data["health"].append(hrow)
        L.append(f"| {arm} | {hrow['ok']} | {hrow['timeout']} | "
                 f"{hrow['exit_nonzero']} | {hrow['grader_error']} | "
                 f"{hrow['leak_suspect']} | {hrow['usage_missing']} | {hrow['blocked']} |")
    for hrow in report_data["health"]:
        if hrow.get("upstream_errors"):
            L.append(f"\n> 上游（{hrow['arm']}）：{hrow['upstream_requests']} 次请求，非 2xx 或中途断开 {hrow['upstream_errors']} 次"
                     f"（{hrow['upstream_errors'] / max(hrow['upstream_requests'], 1) * 100:.1f}%；其中中途断开 {hrow['upstream_incomplete']} 次，"
                     "断开的请求按缺账处理）")
    L.append("\n## 各臂总览\n")
    L.append("| 臂 | 次数 | 正确率 | 记账覆盖 | 缓存命中 tok | 普通输入 tok | 5 分钟写入 tok | 1 小时写入 tok | 输出 tok | 估算费用 " + CUR + " | 总耗时 h | 工具调用 | API 请求 | 每答对一题费用 " + CUR + " | 输出占费用 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    # P1-16：选择题有猜测地板（4 选项 25%、10 选项 10%）。26/110 主测是 mcq，地板 ≈4.7pp，与非劣界 5pp 同量级，
    # 所以报告里同时给「扣掉地板后的净正确率」，让读者知道多少分来自猜。
    FLOOR = {}
    try:
        import re as _re
        _root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks")
        for _tid in os.listdir(_root):
            _tj = os.path.join(_root, _tid, "task.json")
            if not os.path.isfile(_tj):
                continue
            _t = json.load(open(_tj, encoding="utf-8"))
            if _t.get("grader") == "mcq":
                _n = len(_re.findall(r"^[A-J][.] ", _t.get("prompt") or "", flags=_re.M)) or 10
                FLOOR[_tid] = 1.0 / max(_n, 2)
    except Exception:
        FLOOR = {}
    # R5：缺题必须显示出来：交集剔掉的往往正是「该臂跑不动」的题，静默剔掉会系统性高估该臂
    SENS, MISS = [], {}
    overview_usage_notes = []
    for arm in sorted(res):
        n, acc, t = summarize(res[arm]); correct = sum(r["pass"] for r in res[arm].values())
        u_ok = int(t["usage_ok"]); u_miss = int(t["usage_missing"]); corr_u = int(t["correct_with_usage"])
        has_usage = u_ok > 0
        partial_usage = 0 < u_ok < n
        cov = round(u_ok / max(n, 1), 4)
        hit_m = round(t["hit"] / 1e6, 4) if has_usage else None
        miss_m = round(t["miss"] / 1e6, 4) if has_usage else None
        write_5m_m = round(t["write_5m"] / 1e6, 4) if has_usage else None
        write_1h_m = round(t["write_1h"] / 1e6, 4) if has_usage else None
        out_m = round(t["out"] / 1e6, 4) if has_usage else None
        cost_v = round(t["cost"], 4) if has_usage else None
        cpc_v = round(t["cost"] / corr_u, 6) if (has_usage and corr_u > 0) else None
        out_share = (round((t["out"] * price.get("output", 8) / 1e6) / t["cost"] * 100, 1)
                     if (has_usage and t["cost"] > 0) else (0.0 if has_usage else None))
        ov_row = {
            "arm": arm, "n": n, "correct": int(correct), "acc_pct": round(acc * 100, 2),
            "usage_ok": u_ok, "usage_missing": u_miss, "usage_coverage": cov, "cost_partial": partial_usage,
            "hit_m": hit_m, "miss_m": miss_m, "write_5m_m": write_5m_m, "write_1h_m": write_1h_m, "out_m": out_m,
            "cost": cost_v, "wall_h": round(t["wall"] / 3600, 4),
            "tool_calls": int(t["tool_calls"]), "requests": int(t["requests"]),
            "cost_per_correct": cpc_v,
            "output_cost_pct": out_share,
        }
        if baseline_recorded_info and baseline_recorded_info["arm"] == arm:
            ov_row["cost_recorded"] = baseline_recorded_info["cost_recorded"]
            ov_row["cost_recorded_currency"] = baseline_recorded_info["currency"]
        report_data["overview"].append(ov_row)
        token_cells = " | ".join(f"{val:.2f}M" if val is not None else "-"
                                 for val in (hit_m, miss_m, write_5m_m, write_1h_m, out_m))
        if cost_v is None:
            cost_cell = "-"
            overview_usage_notes.append(f"`{arm}` 0/{n} 次有完整 token 记账，总费用与单对费用记为空（不按 0 元计入成本图）")
        elif partial_usage:
            cost_cell = f"{cost_v:.2f} (已知 {u_ok}/{n})"
            overview_usage_notes.append(f"`{arm}` 仅 {u_ok}/{n} 次有完整 token 记账，费用与单对费用为已知子集小计")
        else:
            cost_cell = f"{cost_v:.2f}"
        if cpc_v is None:
            cpc_cell = "-"
        elif partial_usage:
            cpc_cell = f"{cpc_v:.4f} (已知 {u_ok}/{n})"
        else:
            cpc_cell = f"{cpc_v:.4f}"
        os_cell = f"{out_share:.0f}%" if out_share is not None else "-"
        L.append(f"| {arm} | {n} | {acc*100:.1f}% | {u_ok}/{n} | {token_cells} | "
                 f"{cost_cell} | {t['wall']/3600:.2f} | {int(t['tool_calls'])} | {int(t['requests'])} | {cpc_cell} | {os_cell} |")
    if overview_usage_notes:
        L.append("\n> 记账覆盖说明：" + "；".join(overview_usage_notes) + "。\n")
    if FLOOR:
        L.append("\n> **扣猜测地板后的净正确率**（逐条记录做机会校正 (对错−地板)/(1−地板) 后再平均："
                 "选择题按选项数取地板，4 选项 25%、10 选项 10%；其它题型地板为 0、原样计分）\n")
        L.append("| 臂 | 原始正确率 | 平均地板 | 净正确率 |")
        L.append("|---|---|---|---|")
        for _arm in sorted(res):
            _rs = res[_arm]
            _n, _acc, _t = summarize(_rs)
            _f = sum(FLOOR.get(_r.get("task_id"), 0.0) for _r in _rs.values()) / max(len(_rs), 1)
            _net = chance_corrected_accuracy(_rs.values(), FLOOR)
            report_data["net_accuracy"].append({
                "arm": _arm, "raw_pct": round(_acc * 100, 2),
                "floor_pct": round(_f * 100, 2), "net_pct": round(_net * 100, 2),
            })
            L.append(f"| {_arm} | {_acc*100:.1f}% | {_f*100:.1f}% | {_net*100:.1f}% |")
    base = res.get(a.base)
    if base:
        L.append(f"\n## 与「{a.base}」的配对比较（非劣效界限 −{a.margin:g} 分）\n")
        L.append(f"| 臂 | 配对题数(簇数) | Δ正确率(分) | 题级 {CONF:.0%} CI | 簇级 {CONF:.0%} CI | 非劣效? | 按题符号检验 b/c, p | 总 token 比 [CI] | 费用比 [CI] | 费用比·不计缓存 | 耗时比 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        power_notes = []
        base_counts = Counter((tid, sha) for tid, sha, _ in base)
        miss_usage_notes = []
        cluster_warn = []
        sample_warn = []
        sha_warn = []
        rubric_warn = []
        for arm in sorted(res):
            if arm == a.base:
                continue
            A, B = res[arm], base
            common, sha_mm, n_only_a, n_only_b = pair_versioned(A, B)
            common_set = set(common)
            same_task_versions = {(t, sha) for t, sha, _ in A} & {(t, sha) for t, sha, _ in B}
            rubric_mismatch = sorted(same_task_versions - common_set, key=lambda k: (k[0], k[1] or ""))
            if rubric_mismatch:
                report_data["grading_mismatches"].extend({"arm": arm, "task_id": tid, "task_sha": sha}
                                                          for tid, sha in rubric_mismatch)
                rubric_warn.append(f"臂 {arm} 与 {a.base} 有 {len(rubric_mismatch)} 道题的评分标准不一致，配对时排除。")
            MISS[arm] = (len(common), n_only_a, n_only_b)
            if sha_mm:
                for m in sha_mm:
                    report_data["sha_mismatches"].append({"arm": arm, **m})
                sample_desc = "、".join(
                    f"{m['task_id']}({arm}={','.join(m['arm_shas'])} vs {a.base}={','.join(m['base_shas'])})"
                    for m in sha_mm[:5]
                )
                if len(sha_mm) > 5:
                    sample_desc += f" 等 {len(sha_mm)} 题"
                sha_warn.append(
                    f"臂 `{arm}` 与 `{a.base}` 有 {len(sha_mm)} 道同题号但题目指纹 (task_sha) 不一致，已排除配对：{sample_desc}（有效配对题数 {len(common)}）"
                )
            pa = per_item({k: v for k, v in A.items() if (k[0], k[1]) in common_set}, lambda r: r["pass"])
            pb = per_item({k: v for k, v in B.items() if (k[0], k[1]) in common_set}, lambda r: r["pass"])
            # 费用/token 只在「两臂都记到了完整账」的同版本题上比：漏记按 0 元入账会把比值拉偏（P0-6）
            Aok = {k: v for k, v in A.items() if (k[0], k[1]) in common_set and not v.get("usage_missing")}
            Bok = {k: v for k, v in B.items() if (k[0], k[1]) in common_set and not v.get("usage_missing")}
            ccom = sorted({(k[0], k[1]) for k in Aok} & {(k[0], k[1]) for k in Bok}, key=lambda x: (x[0], x[1] or ""))
            ccom_set = set(ccom)
            ca = per_item({k: v for k, v in Aok.items() if (k[0], k[1]) in ccom_set}, lambda r: r["usage"].get("cost", 0))
            cb = per_item({k: v for k, v in Bok.items() if (k[0], k[1]) in ccom_set}, lambda r: r["usage"].get("cost", 0))
            miss_cost = len(common) - len(ccom)
            if miss_cost > 0:
                miss_usage_notes.append(f"{arm} 有 {miss_cost}/{len(common)} 题缺记账，已从 token/费用比中剔除")
            tok = lambda r: token_total(r["usage"])
            ta = per_item({k: v for k, v in Aok.items() if (k[0], k[1]) in ccom_set}, tok)
            tb = per_item({k: v for k, v in Bok.items() if (k[0], k[1]) in ccom_set}, tok)
            wa = per_item({k: v for k, v in A.items() if (k[0], k[1]) in common_set}, lambda r: r["wall_s"])
            wb = per_item({k: v for k, v in B.items() if (k[0], k[1]) in common_set}, lambda r: r["wall_s"])
            acc_items = [(pa[t], pb[t]) for t in common]
            cost_items = [(ca[t], cb[t], ta[t], tb[t]) for t in ccom]
            if not acc_items:
                L.append(f"| {arm} | 0 (0) | - | - | - | 无配对题 | - | - | - | - | - |")
                continue
            arm_counts = Counter((tid, sha) for tid, sha, _ in A)
            # S-01：pb 是观测通过率，r=1 时只能是 0/1；按 Jeffreys 平滑后再当模拟用的真值
            design = [(sample_size.jeffreys(round(pb[t] * base_counts[t]), base_counts[t]), arm_counts[t], base_counts[t])
                      for t in common]
            arm_range = [min(arm_counts[t] for t in common), max(arm_counts[t] for t in common)]
            base_range = [min(base_counts[t] for t in common), max(base_counts[t] for t in common)]
            d = sum(x[0] - x[1] for x in acc_items) / len(acc_items) * 100
            lo, hi = bootstrap(acc_items, lambda s: sum(x[0] - x[1] for x in s) / len(s) * 100)
            by_cluster = defaultdict(list)
            for item, cluster in paired_clusters(common, A, B).items():
                by_cluster[cluster].append((pa[item], pb[item]))
            n_clusters = len(by_cluster)
            clo_c, chi_c = bootstrap_clusters(list(by_cluster.values()))
            power = None
            if n_clusters < MIN_CLUSTERS:
                ni = "独立簇不足"
                cluster_warn.append(f"{arm} 只有 {n_clusters} 个独立题簇，至少需要 {MIN_CLUSTERS} 个才能估计簇级区间。")
            else:
                power = {"arm": arm, "base": a.base, "n_items": len(common), "conf": CONF, "margin": a.margin,
                         "reps": arm_range[0] if arm_range == base_range and arm_range[0] == arm_range[1] else None,
                         "arm_reps_range": arm_range, "base_reps_range": base_range, "power": None,
                         "method": "jeffreys", "approximate": True}
                skip = sample_size.power_skip_reason(len(common), min(arm_range[0], base_range[0]))
                if skip:
                    power["skipped"] = skip
                    power_notes.append(f"> 题级功效（{arm} 对 {a.base}）：不估计——{skip}。\n")
                else:
                    estimate = sample_size.design_power(design, a.margin / 100, sims=300, conf=CONF)
                    power["power"] = round(estimate, 3)
                    power_notes.append(f"> 题级功效（{arm} 对 {a.base}）：假设 {len(common)} 道配对题相互独立，"
                                       f"{arm} 每题 {arm_range[0]}–{arm_range[1]} 遍，{a.base} 每题 {base_range[0]}–{base_range[1]} 遍，"
                                       f"在 {CONF:.0%} 置信水平、界限 {a.margin:g} 分、真实 Δ=0 时，估计功效约为 **{estimate:.2f}**"
                                       f"（{sample_size.APPROX_NOTE}）。\n")
                if len(common) < a.min_items or n_clusters < a.min_clusters:
                    ni = "样本不足，不下结论"
                    sample_warn.append(f"{arm} 只有 {len(common)} 道配对题、{n_clusters} 个独立簇（门槛 {a.min_items} 题 / "
                                        f"{a.min_clusters} 簇），小样本下 bootstrap 区间偏窄、误判率偏高，只看方向，不判非劣效。")
                elif lo > -a.margin and clo_c > -a.margin:
                    ni = "是"
                elif lo > -a.margin:
                    ni = "仅题级(簇未过)"
                    cluster_warn.append(f"{arm} 题级下限 {lo:+.1f} > −{a.margin:g}，按 {n_clusters} 个独立簇重抽后下限为 {clo_c:+.1f}。")
                else:
                    ni = "未能证明"
            # R4：超时/非零退出按答错进分母，而「工具面更慢」更容易撞超时 —— 单出一行「仅正常结束」做敏感性对照（按题聚合再 bootstrap）
            _okk = [k for k in A if k in B and (k[0], k[1]) in common_set
                    and str(A[k].get("status")) == "ok" and str(B[k].get("status")) == "ok"]
            if _okk:
                _pa2 = per_item({k: A[k] for k in _okk}, lambda r: r["pass"])
                _pb2 = per_item({k: B[k] for k in _okk}, lambda r: r["pass"])
                _t2 = sorted(_pa2, key=lambda x: (x[0], x[1] or ""))
                _it = [(_pa2[t], _pb2[t]) for t in _t2]
                _d2 = sum(q[0] - q[1] for q in _it) / len(_it) * 100
                _l2, _h2 = bootstrap(_it, lambda s: sum(q[0] - q[1] for q in s) / len(s) * 100)
                SENS.append((arm, len(_t2), len(_okk), _d2, _l2, _h2, len(common) - len(_t2)))
            b, c, mp = sign_test_by_item(acc_items)
            if cost_items:
                tr = ratio(sum(x[2] for x in cost_items), sum(x[3] for x in cost_items))
                tlo, thi = bootstrap(cost_items, lambda s: sum(x[2] for x in s) / sum(x[3] for x in s))
                cr = ratio(sum(x[0] for x in cost_items), sum(x[1] for x in cost_items))
                clo, chi = bootstrap(cost_items, lambda s: sum(x[0] for x in s) / sum(x[1] for x in s))
                na = per_item({k: v for k, v in Aok.items() if (k[0], k[1]) in ccom_set}, lambda r: r["usage"].get("cost_nocache", 0))
                nb = per_item({k: v for k, v in Bok.items() if (k[0], k[1]) in ccom_set}, lambda r: r["usage"].get("cost_nocache", 0))
                nr = ratio(sum(na.values()), sum(nb.values()))  # 敏感性：缓存命中率可能受“谁先跑同一前缀”影响
            else:
                tr = tlo = thi = cr = clo = chi = nr = float("nan")
            wr = ratio(sum(wa.values()), sum(wb.values()))
            report_data["paired"].append({
                "arm": arm, "power": power, "n_items": len(acc_items), "n_clusters": n_clusters,
                "delta_pp": round(d, 2), "item_ci": [_jnum(round(lo, 2)), _jnum(round(hi, 2))],
                "cluster_ci": [_jnum(round(clo_c, 2)), _jnum(round(chi_c, 2))],
                "non_inferior": ni, "mcnemar_b": b, "mcnemar_c": c, "mcnemar_p": round(mp, 4), "mcnemar_unit": "item",
                "tok_ratio": _jnum(round(tr, 4)), "tok_ci": [_jnum(round(tlo, 4)), _jnum(round(thi, 4))],
                "cost_ratio": _jnum(round(cr, 4)), "cost_ci": [_jnum(round(clo, 4)), _jnum(round(chi, 4))],
                "cost_nocache_ratio": _jnum(round(nr, 4)), "wall_ratio": _jnum(round(wr, 4)),
            })
            tok_cell = f"{tr:.2f} [{tlo:.2f}, {thi:.2f}]" if math.isfinite(tr) else "-"
            cost_cell = f"{cr:.2f} [{clo:.2f}, {chi:.2f}]" if math.isfinite(cr) else "-"
            nr_cell = f"{nr:.2f}" if math.isfinite(nr) else "-"
            wr_cell = f"{wr:.2f}" if math.isfinite(wr) else "-"
            cluster_cell = f"[{clo_c:+.1f}, {chi_c:+.1f}]" if math.isfinite(clo_c) else "-"
            L.append(f"| {arm} | {len(acc_items)} ({n_clusters}) | {d:+.1f} | [{lo:+.1f}, {hi:+.1f}] | {cluster_cell} | {ni} | "
                     f"{b}/{c}, {mp:.3f} | {tok_cell} | {cost_cell} | {nr_cell} | {wr_cell} |")
        for w in rubric_warn:
            report_data["meta"]["warnings"].append(w)
            L.append(f"\n> ⚠ {w}\n")
        for w in sha_warn:
            report_data["meta"]["warnings"].append(w)
            L.append(f"\n> ⚠ 题目版本排除：{w}\n")
        for w in cluster_warn:
            report_data["meta"]["warnings"].append(w)
            L.append(f"\n> ⚠ 簇级警示：{w}\n")
        for w in sample_warn:
            report_data["meta"]["warnings"].append(w)
            L.append(f"\n> ⚠ 样本量不足：{w}\n")
        if miss_usage_notes:
            L.append("\n> 记账剔除提示：" + "；".join(miss_usage_notes) + "。\n")
        # 读法提示（P3-4）与功效（P2-5）：区间没做多重比较校正；功效按实际题数与遍数现算。
        L.append(f"\n> **读法提示**：唯一的主终点是**配对 Δ正确率**（按题等权）：题级与簇级 {CONF:.0%} bootstrap 区间下限都 > −{a.margin:g} 分、"
                 f"且配对题 ≥ {a.min_items}、独立簇 ≥ {a.min_clusters} 时才判「非劣效：是」。只有这一个检验，不需要多重比较校正。"
                 "token/费用/耗时比、按题符号检验（同一道题的多遍先取平均）、分维度表和评分卡的综合分与各能力轴都是**描述性**的，"
                 "各自一个区间、未做多重比较校正，不要从中挑一条「显著」的轴下结论（评分卡可用 --adjust holm 做族错误率控制）。\n")
        L.extend(power_notes)
        if len(report_data["paired"]) == 1:
            report_data["power"] = report_data["paired"][0]["power"]
        if SENS:
            L.append("\n### 敏感性：只算「两臂都正常结束」的题\n")
            L.append("| 臂 | 正常结束题数（题×遍） | Δ正确率(分) | %d%% CI | 被排除题数 |" % round(CONF * 100))
            L.append("|---|---|---|---|---|")
            for _arm, _nt, _np, _d, _l, _h, _drop in SENS:
                report_data["sensitivity"].append({
                    "arm": _arm, "n_tasks": _nt, "n_pairs": _np, "delta_pp": round(_d, 2),
                    "ci": [_jnum(round(_l, 2)), _jnum(round(_h, 2))], "dropped": _drop,
                })
                L.append("| %s | %d（%d） | %+.1f | [%+.1f, %+.1f] | %d |" % (_arm, _nt, _np, _d, _l, _h, _drop))
        if MISS:
            L.append("\n### 缺题对账（交集会把这部分题从两臂比较里剔掉）\n")
            L.append("| 臂 | 两臂共同题 | 本臂独缺 | 基准臂独缺 |")
            L.append("|---|---|---|---|")
            for _arm, _t in sorted(MISS.items()):
                report_data["missing"].append({"arm": _arm, "common": _t[0], "arm_only_miss": _t[1], "base_only_miss": _t[2]})
                L.append("| %s | %d | %d | %d |" % (_arm, _t[0], _t[1], _t[2]))
        L.append("\n## 插件诊断与耗时归因\n")
        L.append("| 臂 | 轮次 P50/P90 | 工具调用 P50/P90 | 工具/轮 | 首轮静态输入 P50 | 峰值上下文 P50/P90 | 疑似压缩 (正确率) | API 耗时 h | 本地工具耗时 h (占比 / P50) |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        diag_by_arm = {}
        for arm in sorted(res):
            dg = diagnostics(res[arm])
            if arm in events_unavailable:
                dg = mark_events_unavailable(dg)
            diag_by_arm[arm] = dg
            report_data["diagnostics"][arm] = dg
            comp_cell = f"{dg['comp_n']} ({dg['comp_acc']*100:.0f}%)" if dg["comp_acc"] is not None else "0"
            api_cell = f"{dg['api_h']:.2f}" if dg["has_api_timing"] else "-"
            loc_cell = f"{dg['local_h']:.2f} ({dg['local_share']*100:.0f}% / {dg['local_p50']:.1f}s)" if dg["has_api_timing"] else "-"
            L.append(
                f"| {arm} | {dg['turns_p50']:.0f}/{dg['turns_p90']:.0f} | {dg['tools_p50']:.0f}/{dg['tools_p90']:.0f} | "
                f"{dg['tools_per_turn']:.2f} | {dg['first_p50']/1e3:.1f}k | {dg['peak_p50']/1e3:.1f}k/{dg['peak_p90']/1e3:.1f}k | "
                f"{comp_cell} | {api_cell} | {loc_cell} |"
            )
        if any(dg.get("queue_h") or dg.get("backoff_h") for dg in diag_by_arm.values()):
            L.append("\n> 不计入本地工具耗时的等待：" + "；".join(
                f"{arm} 熔断排队 {dg.get('queue_h', 0.0):.2f} h、供应商退避 {dg.get('backoff_h', 0.0):.2f} h"
                for arm, dg in sorted(diag_by_arm.items())) + "（wall_s 只含最后一次尝试；本地工具耗时按各次尝试的运行时间之和减 API 耗时）")
        if any(dg["has_event_tools"] for dg in diag_by_arm.values()):
            L.append("\n## 工具级耗时、裁切返工与真实压缩归因\n")
            L.append("| 臂 | 事件工具调用 | 事件工具总耗时 s | 工具错误 | 裁切次数 (字数/tok) | 裁切后返工 (返工率) | 真实压缩 (耗时 s / 正确率) | LLM 重试 |")
            L.append("|---|---:|---:|---:|---|---|---|---|")
            for arm in sorted(diag_by_arm):
                dg = diag_by_arm[arm]
                if dg.get("events_unavailable"):
                    L.append(f"| {arm} | 快照未保存 | 快照未保存 | 快照未保存 | 快照未保存 | 快照未保存 | 快照未保存 | 快照未保存 |")
                    continue
                prune_cell = (f"{dg['pruned_count']} ({dg['pruned_chars']/1e3:.1f}k字"
                              + (f"/{dg['pruned_tokens']/1e3:.1f}ktok" if dg["pruned_tokens"] else "") + ")") if dg["pruned_count"] else "0"
                reread_cell = f"{dg['reread_after_prune']} ({dg['reread_rate']*100:.0f}%)" if dg["pruned_count"] else "0"
                rcomp_cell = (f"{dg['real_comp_events']} ({dg['real_comp_dur_s']:.1f}s"
                              + (f" / {dg['real_comp_acc']*100:.0f}%" if dg["real_comp_acc"] is not None else "") + ")") if dg["real_comp_events"] else "0"
                L.append(
                    f"| {arm} | {dg['ev_tool_calls']} | {dg['ev_tool_dur_s']:.2f} | {dg['ev_tool_errors']} | "
                    f"{prune_cell} | {reread_cell} | {rcomp_cell} | {dg['llm_retries']} |"
                )
            tool_rows = []
            for arm in sorted(diag_by_arm):
                for tname, ts in list(diag_by_arm[arm]["tool_stats"].items())[:8]:
                    tool_rows.append((arm, tname, ts))
            if tool_rows:
                L.append("\n### 分工具耗时明细（各臂 Top 8）\n")
                L.append("| 臂 | 工具 | 调用数 | 次/运行 | 均耗时 ms | 累计耗时 s | 错误 | 触发裁切 |")
                L.append("|---|---|---:|---:|---:|---:|---:|---:|")
                for arm, tname, ts in tool_rows:
                    L.append(
                        f"| {arm} | `{tname}` | {ts['calls']} | {ts['calls_per_run']:.2f} | "
                        f"{ts['avg_ms']:.1f} | {ts['dur_s']:.2f} | {ts['errors']} | {ts['pruned']} |"
                    )
        L.append("\n## 分维度（仅描述，题数少不做检验）\n")
        dims = sorted({r["dimension"] for v in res.values() for r in v.values()})
        L.append("| 维度 | " + " | ".join(f"{arm} 正确率 / 费用{CUR}" for arm in sorted(res)) + " |")
        L.append("|---|" + "---|" * len(res))
        for dim in dims:
            cells = []
            drow = {"dimension": dim, "arms": {}}
            for arm in sorted(res):
                rs = [r for r in res[arm].values() if r["dimension"] == dim]
                if rs:
                    apct = sum(r["pass"] for r in rs) / len(rs) * 100
                    u_rs = [r for r in rs if not r.get("usage_missing")]
                    cst = sum(r["usage"].get("cost", 0) for r in u_rs) if u_rs else None
                    partial_d = 0 < len(u_rs) < len(rs)
                    drow["arms"][arm] = {
                        "n": len(rs), "acc_pct": round(apct, 2),
                        "cost": round(cst, 4) if cst is not None else None,
                        "usage_ok": len(u_rs), "cost_partial": partial_d,
                    }
                    cstr = "-" if cst is None else (f"{cst:.2f}({len(u_rs)}/{len(rs)})" if partial_d else f"{cst:.2f}")
                    cells.append(f"{apct:.0f}% / {cstr}")
                else:
                    cells.append("-")
            report_data["dimensions"].append(drow)
            L.append(f"| {dim} | " + " | ".join(cells) + " |")
        report_data["disagreements"] = build_disagreement_rows(res, a.base)
        if a.disagreements:
            open(a.disagreements, "w", encoding="utf-8").write(build_disagreements_md(res, a.base))
    else:
        for arm in sorted(res):
            dg = diagnostics(res[arm])
            report_data["diagnostics"][arm] = mark_events_unavailable(dg) if arm in events_unavailable else dg
    for arm, dg in report_data["diagnostics"].items():
        if dg["event_read_errors"]:
            counts = "、".join(f"{reason} {count} 份" for reason, count in sorted(dg["event_read_errors"].items()))
            warning = f"臂 {arm} 有事件日志无法读取（{counts}），工具与会话统计覆盖可能不足。"
            report_data["meta"]["warnings"].append(warning)
            L.append(f"\n> {warning}\n")
    txt = "\n".join(L) + "\n"
    print(txt)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(txt)
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            dump_json(report_data, f, indent=1)


if __name__ == "__main__":
    main()
