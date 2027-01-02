#!/usr/bin/env python3
"""汇总与统计检验：把各臂的判分结果和记账代理日志合起来，输出对比报告（Markdown）。

用法：python analyze.py --runs runs --base std --margin 5
只用标准库。核心思路（通俗版见 docs/design.md 第 4 节）：
  * 配对：同一道题在两个臂上比，题目难易的差异被抵消，只剩“插件带来的差别”。
  * 正确率差 Δ：先把每题的多次重复取平均，再对“题”做 10000 次 bootstrap 重抽样，得到 95% 置信区间。
  * 非劣效：按候选臂数校正；正式比较通过设计和样本门槛、题级与簇级下限都 > −margin 才判通过。
  * 描述性符号检验：先按题聚合各遍，再对有分歧的题做双侧精确二项检验。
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
import events as _events, external_suite, integrity, outcomes, provenance, request_quality, sample_size, suites  # noqa: E402
from request_quality import model_unconfirmed  # noqa: E402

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
        required = (*PRICE_REQUIRED, *(k for k in ("cache_write_5m", "cache_write_1h") if k in p))
        missing = [k for k in required if not _nonnegative_number(p.get(k))]
        if missing:
            raise SystemExit(f"价表缺少或不是非负数的键：{', '.join(missing)}（需要 {', '.join(PRICE_REQUIRED)}）")
    return p


EXCLUDED = []
BLOCKED = {}
SUPERSEDED = {}  # arm -> 被较新的「排除类」记录覆盖掉的旧有效成绩条数（审计 S-11）
SCORE_CONFLICTS = []  # 同格、同时间戳但评分/版本矛盾；不能按文件行序决定采信哪条
EVIDENCE_CONFLICTS = []  # 同格、同时间戳且同成绩，但用量归属或耗时证据矛盾；相应指标不作推断
_SEEN = {}  # 去重用 (arm, task, task_sha, rep) -> 最新记录
VERSIONED = {}  # arm -> {(task_id, task_sha, rep): rec}，完整保留不同题目版本
INPUT_TOKEN_FIELDS = ("hit", "miss", "write_5m", "write_1h")
TOKEN_FIELDS = (*INPUT_TOKEN_FIELDS, "out")
CACHE_WRITE_FIELDS = (("write_5m", "ephemeral_5m_input_tokens"), ("write_1h", "ephemeral_1h_input_tokens"))


def _nonnegative_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


UNCLASSIFIED_DIMENSION = "未分类"


def dimension_label(rec):
    """分维度汇总用的维度名：旧账本/极简记录缺少 dimension 时归入「未分类」，报告照常输出（审计 S-F4）。"""
    d = rec.get("dimension") if isinstance(rec, dict) else None
    if d is None or (isinstance(d, str) and not d.strip()):
        return UNCLASSIFIED_DIMENSION
    return d if isinstance(d, str) else str(d)


def is_usable(r):
    return outcomes.usable(r)


def pre_pass_rates(paths, arm=None, experiment=None, *, accepted_shas=None):
    """估计功效和权重前核对预跑输入。显式文件列表保留底层抢救完整行的旧接口。"""
    if isinstance(paths, (str, os.PathLike)) and os.path.isdir(paths):
        integrity.require_intact(paths)
        source = outcomes.ledger_rows(paths, accepted_shas=accepted_shas, use_recorded_alias=True)
    else:
        files = paths
        if isinstance(paths, (str, os.PathLike)):
            files = [paths] if os.path.isfile(paths) else sorted(glob.glob(os.fspath(paths)))
            print("预跑只核查指定的成绩文件。要同时核对运行登记和未评分作答，请用 --pre 指定目录。", file=sys.stderr)
            for fp in files:
                if not os.path.isfile(fp):
                    raise SystemExit(f"预跑输入不是成绩文件：{fp}")
                integrity.require_reviewed(os.path.dirname(fp))
                with open(fp, "rb") as f:
                    for n, raw in enumerate(f, 1):
                        if raw.strip() and not isinstance(integrity.parse_line(raw), dict):
                            raise SystemExit(f"预跑成绩存在损坏行，请先核查：{fp}:{n}")
        source = (r for fp in files for r in outcomes.result_rows(fp))
    rows = [r for r in source if r.get("task_id") and (not arm or r.get("arm") in (None, arm))]
    selected = provenance.select_experiment([r for r in rows if r.get("status") != "dry"] or rows, experiment)
    rows = [r for r in rows if provenance.experiment_id(r) == selected]
    if len({r.get("arm") for r in rows if r.get("arm")}) > 1:
        raise SystemExit("预跑输入包含多个臂，请用 --arm 指定基准臂")
    latest = {}
    for r in rows:
        key = (r["task_id"], task_version(r), outcomes.checked_rep(r) if "rep" in r else None)
        prev = latest.get(key)
        if prev is None or outcomes.stamp(r) > outcomes.stamp(prev):
            latest[key] = r
    ambiguous_tids = set()
    # 同一题号的最新时间戳对应多个题目版本（即使分数相同）也不能按行序任选一个。
    newest_stamp, newest_versions = {}, defaultdict(set)
    for (tid, sha, _), r in latest.items():
        stamp = outcomes.stamp(r)
        if tid not in newest_stamp or stamp > newest_stamp[tid]:
            newest_stamp[tid] = stamp
            newest_versions[tid] = {sha}
        elif stamp == newest_stamp[tid]:
            newest_versions[tid].add(sha)
    newest = {}
    for tid, shas in newest_versions.items():
        if len(shas) > 1:
            ambiguous_tids.add(tid)
            print(f"⚠ 预跑记录 {tid} 的最新时间戳相同但题目版本不同，无法确定最新版本；该题不参与预跑口径，请先重评或修正时间戳",
                  file=sys.stderr)
        newest[tid] = (newest_stamp[tid], next(iter(shas)))
    issues = outcomes.pilot_issues(r for r in rows if task_version(r) == newest[r["task_id"]][1])
    if issues or ambiguous_tids:
        print("预跑质量未通过，不能估计功效或难度权重。" + "；".join(issues[:8]), file=sys.stderr)
        raise SystemExit(2)
    by_task = defaultdict(list)
    criteria = defaultdict(set)
    for (tid, sha, _), r in latest.items():
        if tid not in ambiguous_tids and newest[tid][1] == sha and is_usable(r):
            by_task[tid].append(outcomes.normalize(r)["pass"])
            criteria[tid].add(provenance.grading_key(r))
    if any(not outcomes.same_grading(tid, newest[tid][1], keys) for tid, keys in criteria.items()):
        raise SystemExit("同题预跑记录含多套评分标准，请先重评")
    return {tid: (newest[tid][1], values) for tid, values in by_task.items()}


def task_version(r):
    """返回单条记录对应的题目指纹版本（无指纹旧记录返回 None）。"""
    if not isinstance(r, dict):
        return None
    sha = r.get("task_sha")
    return str(sha) if sha else None


def usage_token_counts(u):
    """返回计价用的 token 分类。请求必须同时包含完整输入和输出字段。"""
    if not isinstance(u, dict) or u.get("usage_decode_error"):
        return None
    # OpenAI / DeepSeek 协议：completion_tokens + (prompt_cache_hit/miss_tokens 或 prompt_tokens)
    if _nonnegative_number(u.get("completion_tokens")):
        fields = ("prompt_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
        if any(k in u and not _nonnegative_number(u[k]) for k in fields):
            return None
        out = float(u["completion_tokens"])
        has_hit = _nonnegative_number(u.get("prompt_cache_hit_tokens"))
        has_miss = _nonnegative_number(u.get("prompt_cache_miss_tokens"))
        if has_hit and has_miss:
            if "prompt_tokens" in u and u["prompt_cache_hit_tokens"] + u["prompt_cache_miss_tokens"] != u["prompt_tokens"]:
                return None
            return {"hit": float(u["prompt_cache_hit_tokens"]), "miss": float(u["prompt_cache_miss_tokens"]), "out": out}
        if _nonnegative_number(u.get("prompt_tokens")):
            total = float(u["prompt_tokens"])
            hit = float(u.get("prompt_cache_hit_tokens", 0)) if has_hit else 0.0
            if has_miss:
                hit = total - float(u["prompt_cache_miss_tokens"])
            if not 0 <= hit <= total:
                return None
            return {"hit": hit, "miss": total - hit, "out": out}
    # Anthropic Messages 协议：input_tokens + output_tokens（缓存读写字段可选）
    if _nonnegative_number(u.get("input_tokens")) and _nonnegative_number(u.get("output_tokens")):
        if any(k in u and not _nonnegative_number(u[k]) for k in ("cache_read_input_tokens", "cache_creation_input_tokens")):
            return None
        hit = float(u.get("cache_read_input_tokens", 0))
        creation = u.get("cache_creation")
        if creation is not None and not isinstance(creation, dict):
            return None
        creation = creation or {}
        if any(key in creation and not _nonnegative_number(creation[key]) for _, key in CACHE_WRITE_FIELDS):
            return None
        writes = {kind: float(creation[key]) if _nonnegative_number(creation.get(key)) else 0.0
                  for kind, key in CACHE_WRITE_FIELDS}
        total_writes = u.get("cache_creation_input_tokens")
        if _nonnegative_number(total_writes):
            # 只给一种 TTL 时，差额属于另一种。早期只有总数的回包沿用默认 5 分钟。
            residual = total_writes - sum(writes.values())
            if residual < 0 or (residual and all(key in creation for _, key in CACHE_WRITE_FIELDS)):
                return None
            writes["write_1h" if "ephemeral_5m_input_tokens" in creation else "write_5m"] += residual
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
    if not all(_nonnegative_number(usage.get(k)) for k in ("hit", "miss", "out")):
        return usage
    if not all(_nonnegative_number(usage.get(k, 0)) for k in ("write_5m", "write_1h")):
        return usage
    new_u = dict(usage)
    old_cost = new_u.get("cost")
    new_cost = sum(new_u.get(k, 0) * rate for k, rate in prices_for_tokens(price).items()) / 1e6
    new_nocache = (sum(new_u.get(k, 0) for k in INPUT_TOKEN_FIELDS) * price["cache_miss"]
                   + new_u["out"] * price["output"]) / 1e6
    if _nonnegative_number(old_cost) and abs(float(old_cost) - new_cost) > 1e-12:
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
    n_recorded = 0
    n_repriced = 0
    recorded_keys = set()
    repriced_keys = set()
    n_missing_tokens = 0
    for k, r in snap_recs.items():
        nr = dict(r)
        if nr.get("usage_conflict") or nr.get("usage_ambiguous"):
            nr.update(usage={}, served_models=[], usage_missing=True)
        if nr.get("usage_log_error"):
            nr["usage_missing"] = True
        if not nr.get("usage_missing") and isinstance(nr.get("usage"), dict) and nr["usage"]:
            orig_u = nr["usage"]
            if _nonnegative_number(orig_u.get("cost")):
                recorded_total += float(orig_u["cost"])
                has_recorded = True
                n_recorded += 1
                recorded_keys.add(k)
            # 只有同时具备 hit/miss/out（及合法写入分类）的记录才真正能按当前价表重算。
            # 旧快照只有 cost 小计时，原值仍是快照币种，绝不能把它加进当前币种的重算总额。
            complete_tokens = (all(_nonnegative_number(orig_u.get(t)) for t in ("hit", "miss", "out"))
                               and all(_nonnegative_number(orig_u.get(t, 0)) for t in ("write_5m", "write_1h")))
            nr["usage"] = reprice_usage(orig_u, price) if complete_tokens else orig_u
            if complete_tokens and _nonnegative_number(nr["usage"].get("cost")):
                repriced_total += float(nr["usage"]["cost"])
                n_repriced += 1
                repriced_keys.add(k)
        # 旧快照只有费用小计、缺分类 token 时，不能沿用旧价或当作零费用。
        u = nr.get("usage") or {}
        if not isinstance(u, dict) or not all(_nonnegative_number(u.get(key)) for key in ("hit", "miss", "out", "cost")) or not all(
                _nonnegative_number(u.get(key, 0)) for key in ("write_5m", "write_1h")):
            nr["usage_missing"] = True
            nr["usage"] = u if isinstance(u, dict) else {}
        repriced[k] = nr

    note = None
    if price_changed or cur_changed:
        sp_str = "/".join(f"{k}={snap_price.get(k)}" for k in price_keys)
        cp_str = "/".join(f"{k}={price_with_writes.get(k)}" for k in price_keys)
        sc_lbl = snap_cur or "未记录"
        same_coverage = recorded_keys == repriced_keys
        if has_recorded and same_coverage:
            rec_part = (f"（快照原账面总额 {snap_cur or ''}{recorded_total:.4f}（{n_recorded} 条）"
                        f" → 按当前价表重算为 {cur_cur}{repriced_total:.4f}；两端覆盖同一组 {n_recorded} 条记录）")
        elif has_recorded and n_repriced:
            both = len(recorded_keys & repriced_keys)
            rec_part = (f"。两项金额的覆盖集合不同，不能当作同一批记录的换算或涨跌："
                        f"快照原账面总额 {snap_cur or ''}{recorded_total:.4f}，覆盖 {n_recorded} 条有原账面金额的记录"
                        f"（其中 {both} 条也可重算）；按当前价表重算总额 {cur_cur}{repriced_total:.4f}，"
                        f"覆盖 {n_repriced} 条有完整 Token 分类且重算成功的记录（其中 {both} 条也有原账面金额）。"
                        "缺完整分类的旧账不参与重算、不混加币种；费用比仅按有完整分类的可计价子集核对")
        elif has_recorded:
            rec_part = (f"（快照原账面总额 {snap_cur or ''}{recorded_total:.4f}（{n_recorded} 条），"
                        "但均缺完整 Token 分类，无法按当前价表重算；不混加币种，费用比不纳入这些旧账）")
        elif n_repriced:
            rec_part = (f"（快照没有可用的原账面总额；仅 {n_repriced}/{len(snap_recs)} 条有完整 Token 分类，"
                        f"按当前价表重算为 {cur_cur}{repriced_total:.4f}；费用比仅按可计价子集核对）")
        else:
            rec_part = ""
        note = (f"⚠ 基线快照价表/币种与当前配置不一致（快照：{sc_lbl} [{sp_str}]；当前：{cur_cur} [{cp_str}]），"
                f"已按当前统一价表重算基线费用以保证费用比可比{rec_part}")
    disputed = sum(bool(r.get("usage_log_error") or r.get("usage_ambiguous")) for r in repriced.values())
    if disputed:
        warning = f"⚠ 基线快照有 {disputed} 份作答的请求记录存疑。请核对原始账本和补写记录后重新导出快照。"
        note = f"{note}\n{warning}" if note else warning
    return repriced, note, (round(recorded_total, 4) if (has_recorded and (price_changed or cur_changed)) else None)


def versioned_map_from_records(recs):
    """把 dict（(tid, rep) 或 (tid, sha, rep)）或记录列表统一转换成 {(tid, task_sha, rep): rec}。

    入参已经过 report_scope 时，旧/新指纹别名会被归一成同一键。此时必须按
    outcomes.stamp 取真正较新的一条，并在同 stamp 证据不一致时拒绝，不能由
    遍历顺序覆盖。旧快照缺少 graded_at 时同 stamp 的别名碰撞因此也会被拒绝。
    """
    grouped = defaultdict(list)
    vals = recs.values() if isinstance(recs, dict) else recs
    for r in vals:
        k = (r["task_id"], task_version(r), r["rep"])
        grouped[k].append(r)
    out = {}
    for k, rows in grouped.items():
        latest = max(outcomes.stamp(r) for r in rows)
        winners = [r for r in rows if outcomes.stamp(r) == latest]
        # 归一化后 task_sha 相同的记录应是同一条冻结结果。仅容忍完全相同的重复。
        # 不能按 JSON 字典序任选：评分、用量归属或耗时不同都会让下游数字看似精确却随行序变化。
        evidence = {json.dumps(r, sort_keys=True, ensure_ascii=False, default=str) for r in winners}
        if len(evidence) > 1:
            raise SystemExit(
                f"基线快照归一化后同一格存在冲突记录：臂 {rows[0].get('arm') or '未知'}，题 {k[0]}，指纹 {k[1]}，第 {k[2]} 遍；"
                f"有 {len(winners)} 条同为最新 stamp={latest} 但证据不一致（需核对评分、用量归属或耗时）。"
                "请重新从原始账本冻结，不能按行序采信。")
        out[k] = winners[0]
    return out


def item_clusters(*maps, only=None):
    clusters = {}
    for records in maps:
        for (tid, sha, _), row in records.items():
            # only=有效配对题：未配对/单臂/评分标准不一致的题不参与报告判定，
            # 它们的题簇声明冲突不应阻断整份报告。
            if only is not None and (tid, sha) not in only:
                continue
            if "cluster" in row.get("design_conflicts", ()):
                continue  # 不能用并列冲突时选出的展示行推断题簇。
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
    return {k for k in shared if outcomes.same_grading(*k, set.union(*(m[k] for m in criteria)))}


def paired_clusters(common, *maps):
    declared = item_clusters(*maps, only=set(common))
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
        if batch and batches.get(tid) != batch:
            return None
        return row

    match.accepted_shas = ({tid: accepted for tid, (_, accepted, _) in tasks.items() if len(accepted) > 1}
                           if tasks_dir else None)
    return match


def scope_records(records, scope):
    return versioned_map_from_records(row for r in records.values() if (row := scope(r)) is not None)


def check_baseline_environment(current, baseline):
    # 并列冲突已有设计问题。展示行不能替整臂决定环境，也不能遮住其他记录的明确不一致。
    def known(rows):
        return {(r.get("experiment") or {}).get("environment_id") for r in rows
                if "experiment" not in r.get("design_conflicts", ())} - {None}
    current_ids = known(r for m in current.values() for r in m.values())
    baseline_ids = known(baseline.values())
    if current_ids and baseline_ids and current_ids != baseline_ids:
        raise SystemExit("基线快照与当前记录的实验环境不同（供应商、运行时或公共设置），请为当前环境冻结基线。")


def requested_items(suite, batch, tasks_dir, config):
    """核对显式题单、外部题库或配置的正式阶段；旧的独立账本不猜测原计划。"""
    ids = suites.load_suite(suite)["task_set"] if suite else None
    if ids is not None and not batch:
        return ids
    cfg = read_config(config)
    external = tasks_dir or cfg.get("suite_dir")
    if not external and not batch and not cfg.get("stages"):
        return set()
    root = external or os.path.join(ROOT, "tasks")
    root = os.path.join(os.path.dirname(os.path.abspath(config)) if config else ROOT, os.path.expanduser(root))
    tasks = [t for t in external_suite.load_tasks_from_dir(root, grader_cmd=cfg.get("external_grader_cmd"))
             if not batch or (t.get("batch") or "base") == batch]
    if ids is not None:
        return ids.intersection(t["task_id"] for t in tasks)
    if not external:
        mains = [t for t in tasks if t.get("role") == "main"]
        tasks = mains or [t for t in tasks if batch and t.get("role") == "suite"]
    return {t["task_id"] for t in tasks}


def served_models(records):
    return {m for r in records.values() for m in r.get("served_models", ())}


def complete_repeats(common, A, B, config, arm, base, requested, baseline=None, excluded=None):
    """只比较遍次对齐且按计划跑完的题。即使第二阶段整段缺失也要核对预定终点。

    只看两臂的交集会漏掉双方同时缺失的格。冻结基线可不在当前配置中，
    但仍须和当前候选臂逐格对齐。没有计划的旧账本只核对观察到的遍次。
    """
    invalid = {key[:2] for key in A.keys() ^ B.keys()}
    issues = []
    if invalid:
        issues.append("两臂题目版本或遍次未对齐")
    stages = config.get("stages") or {}
    # 旧账本可借用另一份配置的价表。计划外题仍报告观测比值，但不能据此下正式结论。
    scheduled = {key for key in common if key[0] in requested}
    for name, rows in ((arm, A), (base, B)):
        pending = (excluded or {}).get(name, ())
        invalid.update((r["task_id"], task_version(r)) for r in pending)
        if not stages or not scheduled or (baseline and name == base):
            continue
        planned = []
        for stage in ("stage1", "stage2"):
            if stage == "stage2" and config.get("final_stage") == "stage1":
                break
            st = stages.get(stage)
            if not st or (st.get("arms") is not None and name not in st["arms"]):
                continue
            start, end = st.get("rep_from"), st.get("rep_to")
            if not (type(start) is int and type(end) is int and 0 <= start < end):
                issues.append(f"{name} 的 {stage} 计划遍次无效")
                invalid.update(common)
                continue
            reps = range(start, end)
            if any(start < other.stop and other.start < end for other in planned):
                issues.append(f"{name} 的阶段计划遍次重叠")
                invalid.update(common)
            planned.append(reps)
            counts = Counter(k[:2] for k in rows if k[2] in reps and k[0] in requested)
            if (stage == "stage1" or config.get("final_stage") == "stage2" or counts
                    or any(r["task_id"] in requested and r.get("rep") in reps for r in pending)):
                missing = {k for k in scheduled if counts[k] != end - start}
                if missing:
                    issues.append(f"{name} 未完成 {stage} 计划遍次")
                    invalid.update(missing)
        extra = {k[:2] for k in rows if k[0] in requested and not any(k[2] in reps for reps in planned)}
        if extra:
            issues.append(f"{name} 含计划外遍次")
            invalid.update(extra)
    return set(common) - invalid, issues


def paired_outcomes(aligned, candidate, base):
    """每个遍次对齐的题版本计一次，保留两个极端以及同率的部分成功。"""
    counts = dict(n=len(aligned), both_perfect=0, both_zero=0, mixed_tie=0, higher=0, lower=0)
    for item in aligned:
        a, b = candidate[item], base[item]
        if a != b:
            counts["higher" if a > b else "lower"] += 1
        elif a == 1:
            counts["both_perfect"] += 1
        elif a == 0:
            counts["both_zero"] += 1
        else:
            counts["mixed_tie"] += 1
    return counts


def clears_margin(lower, margin):
    """下限必须严格越界；消除通过率相减和簇求和在边界附近的浮点噪声（单位：百分点）。"""
    return lower > -margin and not math.isclose(lower, -margin, rel_tol=0, abs_tol=1e-10)


def comparison_arms(config, scores, excluded, base):
    planned = set(provenance.plan_stamp(config, ())["schedule"])
    return (set(scores) | set(excluded) | planned) - {base}


def stage_context(records, excluded, frozen=(), scope=None):
    """评分和请求分别选样。现场账本有最新记录，单臂快照还可能带有原实验其他臂的请求。"""
    entries = [request_quality.evidence(arm, r) for arm, rows in records.items() for r in rows.values()]
    entries.extend(request_quality.evidence(arm, r) for arm, rows in excluded.items() for r in rows)
    entries.extend(row for r in frozen if (row := scope(r) if scope else r) is not None)
    return entries


def comparison_conditions(records, common=None, *, stage_records=()):
    """并发只核对当前对照。请求门槛按阶段对账，计入同一计划同时参测的其余臂。"""
    selected = {name: [r for k, r in rows.items() if common is None or k[:2] in common]
                for name, rows in records.items()}
    wall_issues = concurrency_issues(selected)
    return wall_issues, request_quality.stage_issues(selected, compared_arms=records.keys(), peers=stage_records)


def design_issues(A, B, common, requested, hosts_a, hosts_b, config, arm, base, baseline, excluded, *, checks=None):
    """描述性分差保留；不把不完整的设计当作可下结论的公平对照。"""
    if checks is None:
        checks = comparison_conditions({arm: A, base: B}, common)
    wall_issues, request_issues = checks
    issues = wall_issues + request_issues
    tids = {tid for tid, _ in common}
    if common and not any(r.get("pass") is True for k, r in B.items() if k[:2] in common):
        issues.append("共同题上基准臂无正确作答，无法验证对照的区分能力")
    if len(tids) < len(common):
        issues.append("同一题号有多个共同版本")
    if any(sha is None for _, sha in common):
        issues.append("共同题缺少版本指纹")
    if requested - tids:
        issues.append(f"计划题单有 {len(requested - tids)} 题未能配对")
    if requested and tids - requested:
        issues.append(f"含 {len(tids - requested)} 道计划外题目")
    plan = provenance.plan_stamp(config, requested)
    stop = plan["final_stage"]
    if not requested or stop not in ("stage1", "stage2") or stop not in (config.get("stages") or {}):
        issues.append("缺少可核对的正式题单或预定停止点 final_stage")
    if plan["base"] != base or arm not in plan["schedule"] or (not baseline and base not in plan["schedule"]):
        issues.append("基准臂或候选臂与正式计划不符")
    for name, records in ((arm, A), (base, B)):
        rows = records.values()
        if baseline and name == base:
            if any(not provenance.matches_baseline(r.get("plan"), plan, arm) for r in rows):
                issues.append("冻结基线缺少原计划或与当前对照设计不一致")
        elif any(provenance.digest(r.get("plan")) != provenance.digest(plan) for r in rows):
            issues.append(f"{name} 缺少原计划或题单、阶段、候选臂、模型或界限已更改")
        if any(r.get("model") != plan["model"] or (r.get("experiment") or {}).get("model") != plan["model"]
               or ((r.get("experiment") or {}).get("model_version_expected") or None) != plan["model_version_expected"]
               for r in rows):
            issues.append(f"{name} 实验与当前配置的模型信息不一致")
        if any(not r.get("grading_id") or not r.get("rid") or not (r.get("experiment") or {}).get("id") for r in rows):
            issues.append(f"{name} 缺少评分、答卷或实验标识")
        issues.extend(f"{name} {issue}" for issue in outcomes.quality_issues(rows))
        if not any(r.get("status") == "ok" for r in rows):
            issues.append(f"{name} 没有正常结束的作答，无法确认实验有效")
        if any(model_unconfirmed(r, config) for r in rows):
            issues.append(f"{name} 的服务端模型与指定版本不符或无法核实")
    if len(served_models(A) | served_models(B)) > 1:
        issues.append("成功请求的服务端模型不一致")
    if any(not r.get("model") for rows in (A, B) for r in rows.values()):
        issues.append("部分作答缺少模型名，无法核对模型归属")
    environments = {(r.get("experiment") or {}).get("environment_id") for rows in (A, B) for r in rows.values()}
    versions = {(r.get("experiment") or {}).get("dsh_version") for rows in (A, B) for r in rows.values()}
    if len(environments) != 1 or not all(environments) or len(versions) != 1 or not all(versions):
        issues.append("部分作答缺少实验环境标识、DSH 版本或运行条件不一致")
    if any(k[:2] not in common for k in A.keys() & B.keys()):
        issues.append("评分标准不一致")
    if hosts_a != hosts_b or len(hosts_a) != 1 or "unknown" in hosts_a:
        issues.append("平台混合或不一致")
    if excluded.get(arm) or excluded.get(base):
        issues.append("存在未计分记录")
    return issues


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


def conflict_info(row):
    return {**{key: row.get(key) for key in ("arm", "task_id", "task_sha", "rep")}, **row["evidence_conflict"]}


def load_report(args, price, scope):
    """报告和评分卡共用冻结范围。冻结分数不被现场替换，但仍要核对同一份作答的补账。"""
    meta, frozen = {}, {}
    if args.baseline:
        import snapshot
        meta, records = snapshot.load_snapshot_versioned(args.baseline, expected_arm=args.base)
        frozen = scope_records(records, scope)
        if not frozen:
            raise SystemExit("筛选后基线快照为空，请核对题库指纹、平台和批次")
    load(args.runs, price, scope=scope, experiment=args.experiment,
         baseline_arm=args.base if args.baseline else None, frozen_records=frozen)
    return meta, frozen


def _request_key(row):
    return (outcomes.attempt_key(row), task_version(row), outcomes.usage_tag(row), provenance.digest(row.get("plan")))


def load(runs, price, platform=None, scope=None, experiment=None, baseline_arm=None, *, snapshot_arm=None,
         frozen_records=None):
    EXCLUDED.clear()
    BLOCKED.clear()
    _SEEN.clear()
    VERSIONED.clear()
    SCORE_CONFLICTS.clear()
    EVIDENCE_CONFLICTS.clear()
    res = defaultdict(dict)  # arm -> (task, rep) -> rec（兼容旧接口）
    latest_plain = {}  # (arm, task, rep) -> rec
    candidates = []
    filtered_hosts = defaultdict(list)
    baseline_copies = defaultdict(list)
    # 代理日志只有 tag，没有实验或题目；筛选实验、平台或导出单臂快照前就要发现归属冲突。
    owners, ambiguous = {}, set()
    for r in outcomes.ledger_rows(runs, accepted_shas=getattr(scope, "accepted_shas", None)):
        outcomes.track_usage_owner(r, owners, ambiguous)
        selected_row = scope(r) if scope is not None else r
        if frozen_records and r.get("arm") == baseline_arm and r.get("rid"):
            # 即使原件的新指纹被题库筛掉，也要核对同一作答。合法别名先规范化。
            baseline_copies[outcomes.attempt_key(r)].append(selected_row if selected_row is not None else r)
        if selected_row is not None and (not platform or (r.get("host") or "unknown") == platform):
            candidates.append(selected_row)
        elif r.get("rid"):
            filtered_hosts[outcomes.attempt_key(r), task_version(r)].append(r)
    live = [r for r in candidates if r.get("arm") != baseline_arm] if baseline_arm else candidates
    # 只有空跑记录的新实验不能抢占旧报告；同实验内仍先去重再排除（不能复活旧成绩）。
    # 冻结单臂时用该臂选实验，但仍要恢复同一实验参测各臂的请求。
    target = [r for r in live if r.get("arm") == snapshot_arm] if snapshot_arm else live
    measured = [r for r in target if r.get("status") != "dry"]
    selected = provenance.select_experiment(measured or target, experiment)
    if experiment and target and not any(provenance.experiment_id(r) == selected for r in target):
        raise SystemExit(f"在当前筛选范围找不到实验 {selected}")
    # 审计 S-11：先按 (臂, 题, 指纹, 第几遍) 取最新一条，再判断是否排除。
    # 反过来做的话，较新的 leak_blocked / grader_error / dry 记录被排除后，较旧的有效成绩会顶上来继续计分。
    SUPERSEDED.clear()
    previously_usable = defaultdict(set)
    tied = defaultdict(list)
    for r in live:
        if provenance.experiment_id(r) != selected:
            continue
        vkey = (r["arm"], r["task_id"], task_version(r), outcomes.checked_rep(r))
        if is_usable(r):
            previously_usable[vkey].add(r.get("rid"))
        prev = _SEEN.get(vkey)
        if prev is not None and outcomes.stamp(r) < outcomes.stamp(prev):
            continue
        if prev is not None and outcomes.stamp(r) == outcomes.stamp(prev):
            tied.setdefault(vkey, [prev]).append(r)
        elif prev is None or outcomes.stamp(r) > outcomes.stamp(prev):
            tied.pop(vkey, None)
        if prev is None or outcomes.stamp(r) > outcomes.stamp(prev):
            _SEEN[vkey] = r
    conflict_keys = set()
    canonical_row = lambda row: json.dumps(row, sort_keys=True, ensure_ascii=False, default=str)
    # 平台筛选可以排除另一份答卷，不能把同一 RID 同戳副本的平台矛盾筛掉。
    for vkey, row in _SEEN.items():
        rs = tied.get(vkey, [row])
        other_hosts = [r for r in filtered_hosts.get((outcomes.attempt_key(row), vkey[2]), ())
                       if r.get("host") != row.get("host") and outcomes.stamp(r) == outcomes.stamp(row)]
        if len(rs) == 1 and not other_hosts:
            if row.get("evidence_conflict"):
                EVIDENCE_CONFLICTS.append(conflict_info(row))
            continue
        # 所有同戳并列都按整条记录稳定选取展示行，不能只在评分冲突时稳定。
        display = _SEEN[vkey] = dict(min(rs, key=canonical_row))
        rs = rs + other_hosts
        sigs = set()
        for row in rs:
            nr = outcomes.normalize(row)
            sigs.add((is_usable(row), nr.get("pass"), nr.get("frac"), nr.get("graded"), nr.get("status"),
                      nr.get("grade_status"), provenance.grading_key(nr)))
        if len(sigs) > 1:
            conflict_keys.add(vkey)
            SCORE_CONFLICTS.append({"arm": vkey[0], "task_id": vkey[1], "task_sha": vkey[2], "rep": vkey[3],
                                    "n_records": len(rs), "scores": sorted({str((row.get("pass"), row.get("frac"))) for row in rs})})
        tags = {outcomes.usage_tag(row) for row in rs}
        for flag in ("usage_ambiguous", "usage_log_error", "usage_conflict", "timing_conflict", "multiple_answers", "score_conflict"):
            if any(row.get(flag) for row in rs):
                display[flag] = True
        walls = sorted({outcomes.timing_signature(row) for row in rs})
        kinds = []
        if len(tags) > 1:
            display["usage_conflict"] = True
            kinds.append("用量归属")
        if len(walls) > 1:
            display["timing_conflict"] = True
            kinds.append("耗时证据")
        disputed, conditions = outcomes.tied_evidence(rs)
        if disputed:
            display["design_conflicts"] = disputed
            kinds.extend(disputed)
            for field in ("model", "unverified", "resampled"):
                if field in disputed:
                    display[field] = None
        for key, values in conditions.items():
            if len(values) > 1:
                display.setdefault("concurrency_conflicts", {})[key] = values
                kinds.append(key)
            elif values and _condition_value(display, key) is None:
                display[key] = next(_condition_value(row, key) for row in rs if _condition_value(row, key) is not None)
        if kinds:
            display["evidence_conflict"] = {"n_records": len(rs), "kinds": kinds,
                                            "usage_tags": sorted(map(str, tags)), "timing_evidence": walls}
            EVIDENCE_CONFLICTS.append(conflict_info(display))
    for vkey, r in _SEEN.items():
        r = _SEEN[vkey] = outcomes.normalize(r)
        if not is_usable(r):
            EXCLUDED.append(r)
            BLOCKED[r["arm"]] = BLOCKED.get(r["arm"], 0) + 1
            if vkey in previously_usable:
                SUPERSEDED[r["arm"]] = SUPERSEDED.get(r["arm"], 0) + 1
            continue
        if vkey in conflict_keys:
            r.update(multiple_answers=True, score_conflict=True)
        elif len(previously_usable[vkey]) > 1:
            r["multiple_answers"] = True
        # 快照只导出顶层运行条件。将旧账本嵌套记录中的并发实值也保留下来。
        for key in CONCURRENCY_KEYS:
            values = sorted({str(v) for v in outcomes.condition_values(r, key)})
            if len(values) > 1:
                r.setdefault("concurrency_conflicts", {})[key] = values
            value = _condition_value(r, key)
            if value is not None:
                r[key] = value
        sha = vkey[2]
        VERSIONED.setdefault(r["arm"], {})[(r["task_id"], sha, r["rep"])] = r
        pkey = (r["arm"], r["task_id"], r["rep"])
        if pkey not in latest_plain or float(r.get("ts") or 0) >= float(latest_plain[pkey].get("ts") or 0):
            latest_plain[pkey] = r
            res[r["arm"]][(r["task_id"], r["rep"])] = r
    use = defaultdict(lambda: defaultdict(float))  # tag -> metric
    req_seq = defaultdict(list)  # tag -> [(ts, prompt_tok)]
    api_intervals = defaultdict(list)  # tag -> [(start, end)]，同一 tag 的 API 区间取并集
    served = defaultdict(set)  # 每个 tag 的成功请求服务端模型名
    accounting_errors = set()
    unassigned_log_error = False
    for p in glob.glob(os.path.join(runs, "usage_*.jsonl")):
        marker = p.endswith(".errors.jsonl")
        for _, u in integrity.iter_jsonl_raw(p):  # 直接调用 load 也不能跳过残缺的故障标记。
            if not isinstance(u, dict):
                if marker:
                    unassigned_log_error = True
                continue
            if not isinstance(u.get("tag"), str) or not u["tag"].strip():
                # 无标签的记账故障无法证明只影响其他批次，也不算一次额外请求。
                if marker or "log_write_failed" in u:
                    unassigned_log_error = True
                continue
            if u["tag"] in ambiguous:
                continue
            if marker or "log_write_failed" in u:
                accounting_errors.add(u["tag"])
            if marker:
                continue  # 失败标记不是第二个上游请求。补写的明细仍保留，待人工核对。
            m = use[u["tag"]]
            dur = u.get("dur_s")
            m["requests"] += 1
            if _nonnegative_number(dur):
                ts = u.get("ts")
                if _nonnegative_number(ts):
                    api_intervals[u["tag"]].append((float(ts), float(ts) + float(dur)))
                else:
                    # 旧日志没有开始时间，无法判断重叠，只能按长度相加并保持旧口径。
                    m["api_s"] += dur
            else:
                m["timing_missing_requests"] += 1
            calls = u.get("tool_calls")
            if type(calls) is int and calls > 0:
                m["tool_calls"] += calls
            # 按协议核对计价所需的完整输入+输出 token 字段；缺任一侧（如只有输入缺输出）时保留请求/耗时，但记为缺账
            # 只读上游原样回的顶层字段；代理推导的 derived.prompt_cache_miss_tokens（审计 R-21）只是给外部脚本的参考值，
            # 不当上游值计价——这里的 usage_token_counts 已经能从 prompt_tokens − 命中 算出同一个数
            counts = usage_token_counts(u)
            status = request_quality.response_status(u)
            success = request_quality.successful(status)
            incomplete = status == "incomplete"
            if success:
                # 只统计可确认的单条响应。多个 choice 不是同一轮的多个工具。
                if (type(calls) is int and calls > 0
                        and not u.get("multiple_choices") and not u.get("usage_decode_error")):
                    m["tool_turns"] += 1
                    m["multi_tool_turns"] += int(calls > 1)
                    m["max_tool_batch"] = max(m["max_tool_batch"], calls)
                if isinstance(u.get("resp_model"), str) and u["resp_model"].strip():
                    served[u["tag"]].add(u["resp_model"])
                else:
                    m["model_missing_requests"] += 1
            else:
                # 未知 HTTP 状态也不能证明请求成功，但旧日志的已知 token 仍可计价。
                m["upstream_errors"] += 1
            if incomplete:
                m["incomplete_requests"] += 1
            if counts is not None:
                m["usage_ok_requests"] += 1
                for k, v in counts.items():
                    m[k] += v
                m["reasoning"] += u.get("reasoning_tokens", 0) or 0
                prompt = sum(counts.get(k, 0) for k in INPUT_TOKEN_FIELDS)
                req_seq[u["tag"]].append((float(u.get("ts") or 0.0), prompt))
            if incomplete or (counts is None and (success or u.get("status") is None)):
                # 中途断开的请求即使带了部分 usage 也算缺账：费用只是下限，整条运行从费用比与成本图剔除
                m["usage_missing_requests"] += 1
    windows_by_tag = {}
    for _arm, _vmap in VERSIONED.items():
        for _r in _vmap.values():
            _tag = outcomes.usage_tag(_r)
            _wins = _r.get("attempt_windows")
            if _tag and isinstance(_wins, list) and _wins and all(
                    isinstance(w, (list, tuple)) and len(w) == 2 and all(_nonnegative_number(x) for x in w) for w in _wins):
                windows_by_tag[_tag] = [(float(a), float(b)) for a, b in _wins]
    def merged_intervals(intervals):
        merged = []
        for left, right in sorted(intervals):
            if merged and left <= merged[-1][1]:
                if right > merged[-1][1]:
                    merged[-1] = (merged[-1][0], right)
            else:
                merged.append((left, right))
        return merged
    for tag, intervals in api_intervals.items():
        merged = merged_intervals(intervals)
        wins = windows_by_tag.get(tag)
        if wins:
            # usage_proxy 的 ts/dur_s 是上游等待区间，可能跨出实际 DSH 尝试窗口（失败后重试等）。
            # 先把每个 API 请求裁到该 tag 的尝试窗口，再取并集；否则会把窗口外的上游等待从本地耗时里扣除。
            wins = merged_intervals(wins)
            clipped = []
            for left, right in merged:
                for a, b in wins:
                    lo, hi = max(left, a), min(right, b)
                    if hi > lo:
                        clipped.append((lo, hi))
            use[tag]["api_s"] += sum(right - left for left, right in merged_intervals(clipped))
            use[tag]["api_time_basis"] = "attempt_windows"
        else:
            # 旧记录没有窗口，无法证伪或裁剪；保留原口径并显式标注，不冒充已裁剪值。
            use[tag]["api_s"] += sum(right - left for left, right in merged)
            use[tag]["api_time_basis"] = "legacy_unclipped"
    for tag, seq in req_seq.items():
        seq.sort(key=lambda x: x[0])
        prompts = [x[1] for x in seq]
        m = use[tag]
        m["first_prompt"] = prompts[0] if prompts else 0.0
        m["peak_prompt"] = max(prompts) if prompts else 0.0
        # 代理侧可观测的早压缩代理信号：单次运行内 prompt token 突然回落 >25%（且前值 >= 8k）
        comp = 0
        windows = windows_by_tag.get(tag)
        prev = None; prev_attempt = None
        for ts, cur in seq:
            attempt_idx = None
            if windows:
                attempt_idx = next((i for i, (a, b) in enumerate(windows) if a <= ts <= b), None)
            # 有 attempt 窗口时只在同一 attempt 内比较；跨 attempt/重试的上下文下降不是压缩。
            if prev is not None and (not windows or (attempt_idx is not None and attempt_idx == prev_attempt)):
                if prev >= 8000 and cur < prev * 0.75:
                    comp += 1
            prev = cur; prev_attempt = attempt_idx
        m["compactions"] = float(comp)
    # 请求属于作答。待评、评分故障等未计分记录也要对账，不能由补评增减阶段分母。
    for r in _SEEN.values():
        tag = outcomes.usage_tag(r)
        if tag in ambiguous:
            r["usage_ambiguous"] = True
        if tag in accounting_errors or unassigned_log_error:
            r["usage_log_error"] = True
        if r.get("usage_conflict") or r.get("usage_ambiguous"):
            tag = None  # 同戳有不同 tag 时，两边都不能作为该格的费用或响应证据。
        u = use.get(tag)
        r["served_models"] = sorted(served.get(tag, ()))
        r["usage"] = reprice_usage(u, price) if u else {}
        r["usage_missing"] = (bool(r.get("usage_log_error")) or u is None or u.get("usage_ok_requests", 0) == 0
                              or u.get("usage_missing_requests", 0) > 0)
    if frozen_records:
        for row in frozen_records.values():
            local = outcomes.latest_scores(baseline_copies.get(outcomes.attempt_key(row), ()))
            if not local:
                continue
            # 冻结的是成绩。同一次作答的原件和最新评分若有矛盾，不能因过滤现场基准臂而消失。
            conflicts = set(row.get("design_conflicts", ()))
            for peer in local:
                conflicts.update(peer.get("design_conflicts", ()))
                if task_version(peer) != task_version(row):
                    conflicts.add("task_sha")
                if request_quality.attempt_status(peer) != request_quality.attempt_status(row):
                    conflicts.add("status")
                if provenance.digest(peer.get("plan")) != provenance.digest(row.get("plan")):
                    conflicts.add("plan")
                if outcomes.usage_tag(peer) != outcomes.usage_tag(row):
                    row["usage_conflict"] = True
            if conflicts:
                row["design_conflicts"] = sorted(conflicts)
            # 只用实验、臂、题目版本、遍次、RID、tag 和计划完全相同的记录对账。
            tag = outcomes.usage_tag(row)
            if not tag or not any(_request_key(row) == _request_key(r) for r in local):
                continue
            if tag in ambiguous:
                row["usage_ambiguous"] = True
            if row.get("usage_ambiguous") or row.get("usage_conflict"):
                continue
            before = row.get("usage") or {}
            now = use.get(tag, {})
            if (unassigned_log_error or tag in accounting_errors
                    or any(before.get(k, 0) != now.get(k, 0)
                           for k in ("requests", "upstream_errors", "model_missing_requests"))
                    or set(row.get("served_models", ())) != served.get(tag, set())):
                row["usage_log_error"] = True
    # 手动冒烟需要在评分前核对宿主事件，待评和仅有结构校验的作答也应从归档补算。
    for r in _SEEN.values():
        if not is_usable(r) and r.get("grade_status") not in ("pending", "structural_only"):
            continue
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


def billed_items(common, *maps):
    """各臂必须有相同遍次，且每一遍都记账；缺行与缺账都不能用剩余遍次代替。"""
    if not maps:
        return set()
    shared = set.intersection(*(set(records) for records in maps))
    partial = {key[:2] for records in maps for key, row in records.items()
               if key not in shared or row.get("usage_missing") or row.get("usage_conflict")}
    return (set(common) & {k[:2] for k in shared}) - partial


def per_item(recs, key):
    d = defaultdict(list)
    for k, r in recs.items():
        item_k = (k[0], k[1]) if len(k) == 3 else k[0]
        d[item_k].append(key(r))
    return {t: sum(v) / len(v) for t, v in d.items()}


CONF = 0.95


def percentile_interval(values, conf):
    """双侧最近秩分位。样本数少时，上界可以落在最大值。"""
    vals = sorted(values)
    if not vals:
        return float("nan"), float("nan")
    q = (1 - conf) / 2

    def pick(p):
        # 消除 0.025 * 10000 等恰好落在整数秩上的浮点舍入误差。
        rank = math.ceil(round(p * len(vals), 10))
        return vals[max(0, min(len(vals), rank) - 1)]

    return pick(q), pick(1 - q)


def bootstrap(items, stat, n=10000, seed=20261103, conf=None):
    rng = random.Random(seed); vals = []
    for _ in range(n):
        s = [items[rng.randrange(len(items))] for _ in items]
        try:
            vals.append(stat(s))
        except ZeroDivisionError:
            pass
    return percentile_interval(vals, CONF if conf is None else conf)


def bootstrap_clusters(clusters, n=10000, seed=20261103, conf=None):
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
    return percentile_interval(vals, CONF if conf is None else conf)


def bootstrap_ratio(items, numerator, denominator, n=10000, seed=20261103, conf=None):
    """按题重抽的“总量比”区间，显式保留分母为 0 的重抽，不静默丢样本。

    分母 0 且分子正 → 比值 +∞；0/0 → 未定义。只要存在未定义重抽，整个区间就不可估计；
    存在 +∞ 质量时按扩展分布取分位（上界可能是 +∞）。返回 (lo, hi, info)。
    """
    rng = random.Random(seed); finite = []; pos_over_zero = zero_over_zero = 0
    for _ in range(n):
        s = [items[rng.randrange(len(items))] for _ in items]
        a = sum(numerator(x) for x in s); b = sum(denominator(x) for x in s)
        if b > 0:
            finite.append(a / b)
        elif a > 0:
            pos_over_zero += 1
        else:
            zero_over_zero += 1
    info = {"draws": n, "finite": len(finite), "positive_over_zero": pos_over_zero,
            "zero_over_zero": zero_over_zero, "finite_support": sorted(set(finite))}
    if zero_over_zero:
        return float("nan"), float("nan"), info
    vals = finite + [float("inf")] * pos_over_zero
    lo, hi = percentile_interval(vals, CONF if conf is None else conf)
    return lo, hi, info


def ratio_draw_warning(info, upper):
    """把无穷重抽的占比和实际分位区间分别报告。"""
    draws, infinite = info["draws"], info["positive_over_zero"]
    if info["zero_over_zero"]:
        detail = "区间不可估计"
    else:
        detail = "按扩展分布取分位，区间有限" if math.isfinite(upper) else "上界为 +∞，不能当作有限区间"
    return (f"{draws} 次重抽中 {infinite} 次分母为 0 且分子为正（比值 +∞，占 {infinite / draws:.2%}），"
            f"{info['zero_over_zero']} 次为 0/0 未定义。{detail}。")


def pct(vals, p):
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((len(s) - 1) * p))))
    return s[idx]


def wall_available(r):
    return not r.get("timing_conflict") and _nonnegative_number(r.get("wall_s"))


def active_wall(r):
    """一条记录里 DSH 真正在跑的总时间：各次尝试之和（含供应商重试前失败的那几次），不含排队与退避。"""
    aw = r.get("attempts_wall_s")
    if isinstance(aw, list) and aw and all(_nonnegative_number(x) for x in aw):
        return float(sum(aw))
    return float(r.get("wall_s") or 0.0)


def tool_batches(rows):
    """代理观察到的携带工具调用的完整 2xx 响应。不能由此推断执行器并发度。"""
    samples = [r["usage"] for r in rows if not r.get("usage_log_error")
               and (r.get("usage") or {}).get("tool_turns")]
    total = int(sum(u["tool_turns"] for u in samples))
    multi = int(sum(u["multi_tool_turns"] for u in samples))
    return {"tool_turns": total, "multi_tool_turns": multi,
            "multi_tool_rate": multi / total if total else None,
            "max_tool_batch": max((int(u["max_tool_batch"]) for u in samples), default=None)}


def diagnostics(recs):
    """从代理、运行日志与事件流计算插件级诊断指标（轮次、工具密度、首轮/峰值上下文、API vs 本地工具耗时、
    代理早压缩信号，以及 v1.3 事件级工具耗时、裁切返工率与真实压缩事件）。"""
    rs = list(recs.values())
    # 同戳并列却指向不同用量归属时不能选一条当真实用量：保留字段供审计，但剔除用量诊断。
    with_req = [r for r in rs if not r.get("usage_conflict") and (r.get("usage") or {}).get("requests", 0) > 0]
    with_u = [r for r in rs if not r.get("usage_missing") and not r.get("usage_conflict") and r.get("usage")]
    turns = [r["usage"].get("requests", 0.0) for r in with_req]
    tools = [r["usage"].get("tool_calls", 0.0) for r in with_req]
    first_p = [r["usage"].get("first_prompt", 0.0) for r in with_u if r["usage"].get("first_prompt", 0.0) > 0]
    peak_p = [r["usage"].get("peak_prompt", 0.0) for r in with_u if r["usage"].get("peak_prompt", 0.0) > 0]
    # 部分请求缺时长时不能把缺口算成本地耗时。零秒和未记录不同。
    timed = [r for r in with_req if wall_available(r)
             and not r["usage"].get("timing_missing_requests")
             and _nonnegative_number(r["usage"].get("api_s"))]
    api_list = [r["usage"]["api_s"] for r in timed]
    # 审计 R-03：wall_s 现在只含最后一次真正跑 DSH 的时间；同一记账 tag 下 API 耗时却含了供应商重试前几次尝试的请求。
    # 本地工具耗时 = 各次尝试的 DSH 运行时间之和（attempts_wall_s，旧记录退回 wall_s）− API 耗时；
    # 熔断排队 queue_s 与供应商退避 backoff_s 不是 agent 在干活，单独列出、不算进本地工具耗时。
    local_list = [max(0.0, active_wall(r) - r["usage"]["api_s"]) for r in timed]
    wall_with_api = sum(active_wall(r) for r in timed)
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
    session_partial_runs = 0
    untrusted_fields = Counter()
    for r in rs:
        ev = r.get("events") if isinstance(r.get("events"), dict) else {}
        event_read_errors.update((ev.get("event_read_errors") or {}).values())
        # 审计 S-F1：会话目录在作答期可写，来自会话的诊断字段标为不可信；读取不完整单独计数。
        if ev.get("session_partial") is True:
            session_partial_runs += 1
        for _uf in ev.get("untrusted_fields") or []:
            if isinstance(_uf, str) and _uf:
                untrusted_fields[_uf] += 1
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
    tool_stats = {}
    for k, v in sorted(tool_agg.items(), key=lambda kv: (-kv[1]["dur_ms"], -kv[1]["calls"], kv[0])):
        dur_s = round(v["dur_ms"] / 1000.0, 3)
        avg_ms = round(v["dur_ms"] / max(v["calls"], 1), 2)
        tool_stats[k] = {
            "calls": v["calls"],
            "calls_per_run": round(v["calls"] / n_runs, 2),
            "dur_ms": round(v["dur_ms"], 2),
            "dur_s": dur_s,
            "dur_s_display": f"{dur_s:.2f}",
            "avg_ms": avg_ms,
            "avg_ms_display": f"{avg_ms:.1f}",
            "errors": v["errors"],
            "pruned": v["pruned"],
        }

    turns_p50 = pct(turns, 0.5)
    turns_p90 = pct(turns, 0.9)
    tools_per_turn = tot_tools / max(tot_turns, 1e-9)
    first_p50 = pct(first_p, 0.5)
    peak_p50 = pct(peak_p, 0.5)
    peak_p90 = pct(peak_p, 0.9)
    comp_acc = sum(r["pass"] for r in comp_runs) / max(len(comp_runs), 1) if comp_runs else None
    ev_tool_dur_s = round(ev_tool_dur_ms / 1000.0, 3)
    reread_rate = (reread_after_prune / pruned_count) if pruned_count > 0 else 0.0
    real_comp_dur_s_r = round(real_comp_dur_s, 2)
    local_h = sum(local_list) / 3600.0
    has_api_timing = bool(api_list)

    return {
        "n_runs": len(rs),
        **tool_batches(rs),
        "n_with_u": len(with_u),
        "turns_p50": turns_p50, "turns_p90": turns_p90,
        "tools_p50": pct(tools, 0.5), "tools_p90": pct(tools, 0.9),
        "tools_per_turn": tools_per_turn,
        "first_p50": first_p50, "peak_p50": peak_p50, "peak_p90": peak_p90,
        "comp_n": len(comp_runs),
        "comp_rate": len(comp_runs) / max(len(with_u), 1),
        "comp_acc": comp_acc,
        "nocomp_acc": sum(r["pass"] for r in nocomp_runs) / max(len(nocomp_runs), 1) if nocomp_runs else None,
        "api_h": sum(api_list) / 3600.0,
        "local_h": local_h,
        "local_share": sum(local_list) / max(wall_with_api, 1e-9) if wall_with_api > 0 else 0.0,
        "queue_h": queue_s / 3600.0,
        "backoff_h": backoff_s / 3600.0,
        "local_p50": pct(local_list, 0.5),
        "has_api_timing": has_api_timing,
        "timed_runs": len(timed),
        # v1.3 事件级归因
        "ev_tool_calls": ev_tool_calls,
        "ev_tool_dur_s": ev_tool_dur_s,
        "ev_tool_errors": ev_tool_errors,
        "pruned_count": pruned_count,
        "pruned_chars": pruned_chars,
        "pruned_tokens": pruned_tokens,
        "reread_after_prune": reread_after_prune,
        "reread_rate": reread_rate,
        "real_comp_events": real_comp_events,
        "real_comp_runs": len(real_comp_runs),
        "real_comp_acc": (sum(r["pass"] for r in real_comp_runs) / len(real_comp_runs)) if real_comp_runs else None,
        "real_comp_dur_s": real_comp_dur_s_r,
        "llm_retries": llm_retries,
        "event_read_errors": dict(event_read_errors),
        "session_partial_runs": session_partial_runs,
        "untrusted_fields": dict(untrusted_fields),
        "tool_stats": tool_stats,
        "has_event_tools": bool(ev_tool_calls or pruned_count or real_comp_events or llm_retries),
        "display": {
            "turns_p50": f"{turns_p50:.0f}",
            "turns_p50_p90": f"{turns_p50:.0f}/{turns_p90:.0f}",
            "tools_per_turn": f"{tools_per_turn:.2f}",
            "first_peak_k": f"{first_p50 / 1e3:.1f}k / {peak_p50 / 1e3:.1f}k",
            "comp": f"{len(comp_runs)} ({comp_acc * 100:.0f}%)" if comp_acc is not None else "0",
            "ev_tool_dur_s": f"{ev_tool_dur_s:.2f}",
            "reread": f"{pruned_count} ({reread_rate * 100:.0f}%)" if pruned_count else "0",
            "real_comp": f"{real_comp_events} ({real_comp_dur_s_r:.1f}s)" if real_comp_events else "0",
            "local_h": f"{local_h:.2f}" if has_api_timing else "-",
        },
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
    out["session_partial_runs"] = 0
    out["untrusted_fields"] = {}
    out["events_unavailable"] = True
    out["has_event_tools"] = False
    if isinstance(out.get("display"), dict):
        disp = dict(out["display"])
        for k in ("ev_tool_dur_s", "reread", "real_comp"):
            disp[k] = "快照未保存"
        out["display"] = disp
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
        declared = item_clusters(VA, VB, only=set(common))
        for tid, sha in common:
            ars = [v for (t, s, _), v in VA.items() if t == tid and s == sha]
            brs = [v for (t, s, _), v in VB.items() if t == tid and s == sha]
            pa = sum(r["pass"] for r in ars) / len(ars)
            pb = sum(r["pass"] for r in brs) / len(brs)
            if abs(pa - pb) < 1e-9:
                continue
            dim = dimension_label(ars[0])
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
            delta_val = (pa - pb) * 100.0
            rows.append({
                "arm": arm,
                "base": base_name,
                "task_id": tid,
                "task_sha": sha,
                "cluster": declared.get((tid, sha), suites.cluster_of(tid)),
                "dimension": dim,
                "base_rate": pb,
                "base_rate_display": f"{pb * 100:.0f}%",
                "base_ok": round(pb * len(brs)),
                "base_n": len(brs),
                "arm_rate": pa,
                "arm_rate_display": f"{pa * 100:.0f}%",
                "arm_ok": round(pa * len(ars)),
                "arm_n": len(ars),
                "delta_pp": round(delta_val, 2),
                "delta_display": f"{delta_val:+.0f}",
                "base_turns": round(bturn, 2),
                "base_turns_display": f"{bturn:.1f}",
                "arm_turns": round(aturn, 2),
                "arm_turns_display": f"{aturn:.1f}",
                "base_peak": int(bpeak),
                "base_peak_k_display": f"{bpeak / 1e3:.0f}",
                "base_peak_k_1f_display": f"{bpeak / 1e3:.1f}",
                "arm_peak": int(apeak),
                "arm_peak_k_display": f"{apeak / 1e3:.0f}",
                "arm_peak_k_1f_display": f"{apeak / 1e3:.1f}",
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
                f"{r['base_rate_display']} ({r['base_ok']}/{r['base_n']}) | "
                f"{r['arm_rate_display']} ({r['arm_ok']}/{r['arm_n']}) | "
                f"{r['delta_display']} | {r['base_turns_display']}/{r['arm_turns_display']} | "
                f"{r['base_peak_k_display']}/{r['arm_peak_k_display']} | "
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
        if wall_available(r):
            tot["wall"] += r["wall_s"]
            tot["wall_ok"] += 1
        tot["requests"] += float(u.get("requests") or 0.0)
        tot["tool_calls"] += float(u.get("tool_calls") or 0.0)
        if not u.get("timing_missing_requests"):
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


def _ratio_interval(lo, hi):
    if math.isnan(lo) or math.isnan(hi):
        return "[区间不可估计]"
    return "[" + ", ".join(("+∞" if x > 0 else "-∞") if math.isinf(x) else f"{x:.2f}" for x in (lo, hi)) + "]"


def _jnum(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


# 审计 S-08：非劣效判定的最小样本门槛。百分位 bootstrap 在 n≈24、两三个簇时区间偏窄，
# 名义 2.5% 的误判率实测可到 4%+；题数或独立簇数不够时只报方向，不下非劣效结论。
MIN_NI_ITEMS = 30
MIN_NI_CLUSTERS = 10

# active_shards 随补题数变化，不能当作配置分片 slot_shards。
CONCURRENCY_KEYS = outcomes.CONCURRENCY_KEYS
RUN_CONDITION_KEYS = CONCURRENCY_KEYS + ("reasoning_effort",)
REASONING_MISSING = "provider 默认档/未记录"


def _condition_value(row, key):
    value = next(outcomes.condition_values(row, key), None)
    if value is not None:
        return value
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


def concurrency_issues(records):
    """同臂内或跨臂任一配置出现多个已知值，整组墙钟失去可比性。"""
    issues = []
    for key in CONCURRENCY_KEYS:
        by_arm = {arm: {str(v) for r in rows for v in outcomes.condition_values(r, key)}
                  for arm, rows in records.items()}
        if len(set().union(*by_arm.values())) > 1:
            values = "、".join(f"{a}={'/'.join(sorted(v))}" for a, v in sorted(by_arm.items()) if v)
            issues.append(f"记录的 {key} 不同（{values}），墙钟与本地工具耗时不可比")
    return issues


def run_conditions(res, config=None):
    """报告和评分卡只展示实测记录。保留 config 参数兼容旧调用，不能用新配置填补历史证据。"""
    out, warnings = {}, []
    for arm, rows in sorted(res.items()):
        cond = {}
        unknown = []
        for key in RUN_CONDITION_KEYS:
            seen = [str(v) for r in rows.values() if (v := _condition_value(r, key)) is not None]
            vals = ({str(v) for r in rows.values() for v in outcomes.condition_values(r, key)}
                    if key in CONCURRENCY_KEYS else set(seen))
            missing = len(rows) - len(seen)
            if key in CONCURRENCY_KEYS and missing:
                unknown.append(f"{key} {missing}/{len(rows)} 条")
            if key == "reasoning_effort" and len(vals) > 1:
                warnings.append(f"臂 {arm} 的 reasoning_effort 在不同运行记录里不一致")
            if vals:
                cond[key] = {"value": "/".join(sorted(vals)),
                             "source": "运行记录" + (f"（{missing} 条未写）" if missing else "")}
            elif key == "reasoning_effort":
                cond[key] = {"value": REASONING_MISSING, "source": "未记录"}
            else:
                cond[key] = {"value": "未记录", "source": "未记录"}
        if unknown:
            warnings.append(f"臂 {arm} 的并发条件未记录（{'、'.join(unknown)}），无法核实缺失部分，未按当前配置推定。")
        out[arm] = cond
    warnings.extend(concurrency_issues({arm: rows.values() for arm, rows in res.items()}))
    if len({c["reasoning_effort"]["value"] for c in out.values()}) > 1:
        warnings.append("各臂的 reasoning_effort 不同，对比墙钟与本地工具耗时时要考虑这一点")
    return out, warnings


def sign_test_by_item(items):
    """按题聚合的配对符号检验（审计 S-09）：每道题先把各遍取平均，A 高记 b、B 高记 c、相等不计，
    再做精确二项检验（与 McNemar 精确检验同一公式）。同一道题的多遍重复不再当成独立配对。"""
    b = sum(1 for x, y in items if x > y + 1e-12)
    c = sum(1 for x, y in items if y > x + 1e-12)
    return b, c, mcnemar_exact(b, c)


def sign_test_by_cluster(cluster_task_diffs):
    """描述性符号检验的独立单位是题簇，不是题数或版本数。

    cluster_task_diffs: {cluster: {task_id: [diff, ...]}}。同一题号的多遍/多版本先平均为一票，
    同一簇内各题再等权平均为一票；簇均值高记 b、低记 c、相等不计。
    """
    votes = []
    for tasks in cluster_task_diffs.values():
        means = [sum(v) / len(v) for v in tasks.values() if v]
        if means:
            votes.append(sum(means) / len(means))
    b = sum(1 for x in votes if x > 1e-12)
    c = sum(1 for x in votes if x < -1e-12)
    return b, c, mcnemar_exact(b, c)


def _fmt_p(p):
    """小 p 不能四舍五入成 0：>=0.001 用三位小数，更小用三位有效数字的科学计数。"""
    return f"{p:.3f}" if p >= 0.001 else f"{p:.3g}"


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
    ap.add_argument("--runs", default="runs"); ap.add_argument("--base", help="基准臂（默认读配置的 base_arm，否则 std）")
    ap.add_argument("--margin", type=float, help="非劣效界限（百分点，默认读配置的 margin，否则 5）")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--interim", action="store_true", help="仅作期中诊断，不给正式非劣效结论")
    ap.add_argument("--conf", type=float, default=0.95, help="置信水平；期中检查用 0.99")
    ap.add_argument("--platform", default=None, help="只统计某个平台的运行（windows / wsl / linux）")
    ap.add_argument("--batch", default=None, help="只统计某一批题（base / hard2 / plugin_v1 / agent_v2 / agent_v3 / agent_v4 / agent_v5 / agent_v6 / agent_v7）")
    ap.add_argument("--suite", default=None, help="只统计某个套件的题（如 v2-core / quick / plugin-stress / permissive / full-trusted，旧数据用 v1-core / full）")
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
    config = read_config(a.config)
    with outcomes.grading_scale(config.get("grade_time_scale")):
        return _report(ap, a, config)


def _report(ap, a, config):
    global CONF
    if a.base is None:
        a.base = config.get("base_arm") or "std"
    if a.margin is None:
        a.margin = config.get("margin", 5)
    if not _nonnegative_number(config.get("margin", 5)) or config.get("margin", 5) > 100:
        ap.error("配置 margin 必须是 0 到 100 之间的有限百分点数")
    if not 0 < a.conf < 1:
        ap.error("--conf 必须在 0 和 1 之间")
    if not math.isfinite(a.margin) or not 0 <= a.margin <= 100:
        ap.error("--margin 必须是 0 到 100 之间的有限百分点数")
    if a.min_items < 1 or a.min_clusters < MIN_CLUSTERS:
        ap.error("--min-items 至少为 1，--min-clusters 至少为 2")
    CONF = a.conf
    integrity.require_intact(a.runs)
    price = load_price(a.config)
    scope = report_scope(a.config, a.suite_dir, a.suite, a.batch, a.platform)
    snap_meta, snap_v = load_report(a, price, scope)
    L = []
    res = {arm: dict(vmap) for arm, vmap in VERSIONED.items()}
    baseline_notes = []
    baseline_issues = []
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
            "interim": a.interim,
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
        b_arm = a.base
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
        import snapshot
        baseline_issues = snapshot.inference_issues(snap_meta)
        if baseline_issues:
            baseline_notes.append("。".join(baseline_issues) + "。请从原始账本重新冻结基线。")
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
    if a.baseline:
        excluded[a.base].extend(r for row in snap_meta.get("excluded", []) if (r := scope(row)) is not None)
        EVIDENCE_CONFLICTS.extend(conflict_info(r) for r in res[a.base].values() if r.get("evidence_conflict"))
    stage_records = stage_context(res, excluded, snap_meta.get("stage_peers", []) if a.baseline else (), scope)
    models = {r.get("model") for records in res.values() for r in records.values()}
    actual_model = next(iter(models)) if len(models) == 1 else None
    report_data["meta"]["model"] = actual_model
    if len(models - {None}) > 1:
        raise SystemExit(f"结果包含多个模型 {sorted(models - {None})}，请分批生成报告")
    if None in models:
        warning = "部分作答未记录模型，无法确认其模型归属。"
        report_data["meta"]["warnings"].append(warning)
        L.append(f"> {warning}")
    hosts = {arm: sorted({r.get("host") or "unknown" for r in rs.values()}) for arm, rs in res.items()}
    report_data["meta"]["hosts"] = hosts
    L.append(f"# 对比报告（置信水平 {CONF:.0%}）\n")
    for note in baseline_notes:
        L.append(f"> {note}\n")
    live_rows = [r for arm, records in res.items() if not (a.baseline and arm == a.base) for r in records.values()]
    experiment = next((r["experiment"] for r in live_rows if r.get("experiment")), {})
    model_names = {arm: sorted(served_models(rows)) for arm, rows in res.items()}
    report_data["meta"]["served_models"] = model_names
    for name, names in sorted(model_names.items()):
        L.append(f"服务端返回模型（{name}）：{'、'.join(names) or '未记录'}\n")
    version = experiment.get("dsh_version") if experiment else measured_dsh_version(a.runs)
    report_data["meta"].update({
        "dsh_version": version, "experiment": experiment.get("id", "legacy"),
        "suite_dir": a.suite_dir or config.get("suite_dir"),
        "route": experiment.get("provider"), "upstream": experiment.get("upstream"),
        "configured_model": config.get("model"),
        "model_version_expected": experiment.get("model_version_expected") or config.get("model_version_expected"),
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
        rows = list(res[arm].values())
        conflicts = sum(bool(r.get("usage_ambiguous")) for r in rows)
        if conflicts:
            warning = f"{arm} 有 {conflicts} 条记录的用量 tag 对应多个作答，无法归属；不计入费用、API 耗时与服务端模型统计。"
            report_data["meta"]["warnings"].append(warning)
            L.append(f"> ⚠ {warning}\n")
        known_verification = all(type(r.get("unverified")) is bool for r in rows)
        counts = [r["resampled"] for r in rows if type(r.get("resampled")) is int and r["resampled"] >= 0]
        if not known_verification or len(counts) != len(rows):
            note = f"{arm} 部分验证/重抽信息缺失或无效，未知总数不能视为零。"
            if a.baseline and arm == a.base:
                baseline_notes.append(note)
            report_data["meta"]["warnings"].append(note)
            L.append(f"> {note}\n")
        n_unv = sum(r.get("unverified") is True for r in rows)
        res_rows = [n for n in counts if n]
        report_data["meta"]["unverified"][arm] = n_unv if known_verification else None
        report_data["meta"]["resampled"][arm] = ({"rows": len(res_rows), "cleared": sum(res_rows)}
                                                   if len(counts) == len(rows) else None)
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
    report_data["meta"]["score_conflicts"] = list(SCORE_CONFLICTS)
    report_data["meta"]["evidence_conflicts"] = list(EVIDENCE_CONFLICTS)
    for conflict in EVIDENCE_CONFLICTS:
        disputed = [key for key in conflict["kinds"] if key not in ("用量归属", "耗时证据")]
        if disputed:
            source = "原始作答与关联记录" if conflict.get("source") == "attempts" else "并列最新记录"
            w = (f"臂 {conflict['arm']} 的 {conflict['task_id']}（第 {conflict['rep']} 遍）"
                 f"{source}的证据冲突：{'、'.join(disputed)}，相关对照不作正式判定。")
            report_data["meta"]["warnings"].append(w)
            L.append(f"> ⚠ {w}\n")
        if "用量归属" in conflict["kinds"]:
            w = (f"臂 {conflict['arm']} 的 {conflict['task_id']}（第 {conflict['rep']} 遍）有 {conflict['n_records']} 条"
                 "同格、同时间戳且同成绩的记录，但用量 tag 不同（" + " / ".join(conflict["usage_tags"]) + "）；"
                 "无法确定归属，该格已从费用/token 比、平均成本与用量诊断中剔除。")
            report_data["meta"]["warnings"].append(w)
            L.append(f"> ⚠ {w}\n")
        if "耗时证据" in conflict["kinds"]:
            w = (f"臂 {conflict['arm']} 的 {conflict['task_id']}（第 {conflict['rep']} 遍）有 {conflict['n_records']} 条"
                 "同格、同时间戳且同成绩的记录，但耗时证据（wall_s/attempts_wall_s/attempt_windows/queue/backoff）不同；"
                 "无法确定实际耗时，该格已从耗时比与 API/本地耗时诊断中剔除。")
            report_data["meta"]["warnings"].append(w)
            L.append(f"> ⚠ {w}\n")
    for conflict in SCORE_CONFLICTS:
        w = (f"臂 {conflict['arm']} 的 {conflict['task_id']}（第 {conflict['rep']} 遍）有 {conflict['n_records']} 条"
             "同格、同时间戳记录但评分矛盾（" + " / ".join(conflict["scores"]) + "）；"
             "无法确定应采信哪条，已标记同格冲突：描述性展示按稳定顺序取一条，不代表判定，正式结论拒绝该对照。")
        report_data["meta"]["warnings"].append(w)
        L.append(f"> ⚠ {w}\n")
    if len({tuple(h) for h in hosts.values()}) > 1 or any(len(h) > 1 for h in hosts.values()):
        _pw = ("各臂的运行平台不一致或混了多个平台。DSH 桌面端（Windows）与 WSL 在编程题上的得分本身就有差距，"
               "混在一起比会把平台差异算成插件差异。请用 --platform 分开出报告。")
        report_data["meta"]["warnings"].append(_pw)
        L.append(f"> ⚠ {_pw}\n")
    L.append("## 运行健康度\n")
    L.append("| 臂 | 正常结束 | 超时 | 非零退出 | 判分器报错 | 疑似偷看答案 | 代理没记到 token | 其他排除（含低信任） | 其中低信任 |")
    L.append("|---|---|---|---|---|---|---|---|---|")
    for arm in sorted(set(res) | set(excluded)):
        rs = list(res.get(arm, {}).values())
        omitted = excluded[arm]
        blocked = [r for r in omitted if not r.get("leak_suspect") and "grader_error" not in (r.get("detail") or {})
                   and r.get("grade_status") != "pending"]
        hrow = {
            "arm": arm,
            "pending": sum(r.get("grade_status") == "pending" for r in omitted),
            "ok": sum(r.get("status", "ok") == "ok" for r in rs),
            "timeout": sum(r.get("status") == "timeout" for r in rs),
            "exit_nonzero": sum(str(r.get("status")).startswith("exit") for r in rs),
            "grader_error": sum("grader_error" in (r.get("detail") or {}) for r in omitted),
            "leak_suspect": sum(bool(r.get("leak_suspect", False)) for r in omitted),
            "usage_missing": sum(bool(r.get("usage_missing", not r["usage"].get("requests"))) for r in rs),
            "blocked": len(blocked),
            "low_trust": sum(outcomes.low_trust(r) for r in blocked),
        }
        # 上游错误率（审计 R-01）：用量日志里非 2xx 与中途断开（incomplete）的请求
        requests = rs + omitted
        hrow["upstream_requests"] = int(sum(float((r.get("usage") or {}).get("requests") or 0) for r in requests))
        hrow["upstream_errors"] = int(sum(float((r.get("usage") or {}).get("upstream_errors") or 0) for r in requests))
        hrow["upstream_incomplete"] = int(sum(float((r.get("usage") or {}).get("incomplete_requests") or 0) for r in requests))
        report_data["health"].append(hrow)
        L.append(f"| {arm} | {hrow['ok']} | {hrow['timeout']} | "
                 f"{hrow['exit_nonzero']} | {hrow['grader_error']} | "
                 f"{hrow['leak_suspect']} | {hrow['usage_missing']} | {hrow['blocked']} | {hrow['low_trust']} |")
    for hrow in report_data["health"]:
        if hrow["pending"]:
            message = f"{hrow['arm']} 有 {hrow['pending']} 份作答尚无对应评分，请先运行 grade。"
            report_data["meta"]["warnings"].append(message)
            L.append(f"\n> ⚠ {message}\n")
        if hrow.get("upstream_errors"):
            L.append(f"\n> 上游（{hrow['arm']}）：{hrow['upstream_requests']} 次请求，非 2xx 或中途断开 {hrow['upstream_errors']} 次"
                     f"（{hrow['upstream_errors'] / max(hrow['upstream_requests'], 1):.2%}；其中中途断开 {hrow['upstream_incomplete']} 次，"
                     "断开的请求按缺账处理）")
    if any(h["upstream_errors"] for h in report_data["health"]):
        L.append("\n> 分臂汇总用于诊断。正式判定按实验和原计划阶段分别合计参测各臂入选答卷的全部请求，"
                 f"包括重试前的失败请求。每阶段的非 2xx 或中途断开占比须低于 {request_quality.ERROR_LIMIT_PERCENT}%。\n")
    n_low_trust = sum(h["low_trust"] for h in report_data["health"])
    if n_low_trust:
        message = (f"有 {n_low_trust} 条记录属于仅供诊断的题目或判分器标记为低信任（detail.high_trust=false），"
                   "已从计分与非劣效结论中排除。")
        report_data["meta"]["warnings"].append(message)
        L.append(f"\n> ⚠ {message}\n")
    L.append("\n## 各臂总览\n")
    L.append("按有效作答次数汇总；各题遍次不等时，不等同于下方按题等权的配对主终点。\n")
    L.append("| 臂 | 次数 | 正确率 | 记账覆盖 | 缓存命中 tok | 普通输入 tok | 5 分钟写入 tok | 1 小时写入 tok | 输出 tok | 估算费用 " + CUR + " | 总耗时 h | 工具调用 | API 请求 | 每答对一题费用 " + CUR + " | 输出占费用 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    # P1-16：选择题有猜测地板（4 选项 25%、10 选项 10%）。26/110 主测是 mcq，地板 ≈4.7pp，与非劣界 5pp 同量级，
    # 所以报告里同时给「扣掉地板后的净正确率」，让读者知道多少分来自猜。
    FLOOR = {}
    try:
        import re as _re
        _root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tasks")
        for _tid in ([] if report_data["meta"]["suite_dir"] else os.listdir(_root)):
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
        tok_disp = [f"{val:.2f}M" if val is not None else "-"
                    for val in (hit_m, miss_m, write_5m_m, write_1h_m, out_m)]
        token_cells = " | ".join(tok_disp)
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
        wall_cell = f"{t['wall']/3600:.2f}" if t["wall_ok"] == n else f"- ({int(t['wall_ok'])}/{n})"
        ov_row = {
            "arm": arm, "n": n, "correct": int(correct), "acc_pct": round(acc * 100, 2),
            "acc_display": f"{acc*100:.1f}%",
            "usage_ok": u_ok, "usage_missing": u_miss, "usage_coverage": cov, "cost_partial": partial_usage,
            "hit_m": hit_m, "miss_m": miss_m, "write_5m_m": write_5m_m, "write_1h_m": write_1h_m, "out_m": out_m,
            "hit_m_display": tok_disp[0], "miss_m_display": tok_disp[1], "write_5m_m_display": tok_disp[2],
            "write_1h_m_display": tok_disp[3], "out_m_display": tok_disp[4],
            "cost": cost_v, "cost_display": cost_cell, "wall_ok": int(t["wall_ok"]),
            "wall_h": round(t["wall"] / 3600, 4) if t["wall_ok"] == n else None, "wall_display": wall_cell,
            "tool_calls": int(t["tool_calls"]), "requests": int(t["requests"]),
            "cost_per_correct": cpc_v, "cost_per_correct_display": cpc_cell,
            "output_cost_pct": out_share, "output_cost_pct_display": os_cell,
        }
        if baseline_recorded_info and baseline_recorded_info["arm"] == arm:
            ov_row["cost_recorded"] = baseline_recorded_info["cost_recorded"]
            ov_row["cost_recorded_currency"] = baseline_recorded_info["currency"]
        report_data["overview"].append(ov_row)
        L.append(f"| {arm} | {n} | {ov_row['acc_display']} | {u_ok}/{n} | {token_cells} | "
                 f"{cost_cell} | {wall_cell} | {int(t['tool_calls'])} | {int(t['requests'])} | {cpc_cell} | {os_cell} |")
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
    # 一个主终点不等于一次检验：每个候选臂都可能触发独立的非劣效宣称。
    # 保留配置中计划但缺测的臂，避免数据缺失反而降低校正强度。
    candidates = comparison_arms(config, res, excluded, a.base)
    decision_conf = 1 - (1 - CONF) / max(len(candidates), 1)
    level = f"{decision_conf * 100:.4f}".rstrip("0").rstrip(".") + "%"
    report_data["meta"].update(comparison_count=len(candidates), comparison_arms=sorted(candidates),
                               decision_conf=decision_conf, primary_adjust="bonferroni" if len(candidates) > 1 else "none")
    def warn(message):
        report_data["meta"]["warnings"].append(message)
        L.append(f"\n> ⚠ {message}\n")

    shared_count = len(compatible_items(*res.values()))
    report_data["meta"]["scorecard_n_items"] = shared_count
    if len(res) > 1 and not shared_count:
        warn("所有有成绩臂没有共同的同版本、同评分标准题目，跳过评分卡；下表仍逐臂与基准配对。")
    if a.interim:
        warn("期中检查只用于诊断，请按预先确定的样本量完成正式测量；反复查看并择时停止不受区间覆盖率保证。")
    absent = candidates - set(res)
    if absent:
        warn("以下候选臂没有可计分记录，未参与比较：" + "、".join(sorted(absent)))
    if not base:
        report_data["meta"].update(same_paired_items=False, same_billed_items=False, same_runs=False)
        warn(f"基准臂 {a.base} 没有可计分记录，仅展示各臂描述数据，不作配对判断。")
        if a.disagreements:
            with open(a.disagreements, "w", encoding="utf-8") as f:
                f.write("# 分歧题诊断\n\n缺少有效基准记录，未作配对。\n")
    if base:
        pair_sets, cost_sets, design_notes = [], [], []
        requested = requested_items(a.suite, a.batch, a.suite_dir, a.config)
        report_data["meta"]["planned_n_items"] = len(requested) or None
        plan = provenance.plan_stamp(config, requested)
        report_data["meta"]["plan"] = plan
        if requested and plan["final_stage"]:
            L.append(f"\n> 核对计划 `{provenance.digest(plan)}`：{len(requested)} 题，预定终点 {plan['final_stage']}。")
        if not requested:
            warn("没有可核对的原始计划题单，只能检查已记录的覆盖；无法发现所有臂同时漏掉的题。")
        if len(candidates) > 1:
            L.append(f"\n> {len(candidates)} 个候选臂相对同一基线，主终点采用 Bonferroni 校正："
                     f"整组 {CONF:.2%}，每个候选臂的判定区间 {level}。费用、token、敏感性及近似功效仍按标称水平描述。\n")
        L.append(f"\n## 与「{a.base}」的配对比较（非劣效界限 −{a.margin:g} 分）\n")
        L.append(f"| 臂 | 配对题数(簇数) | Δ正确率(分) | 题级 {level} CI | 簇级 {level} CI | 非劣效? | 按独立簇符号检验 b/c, p | 总 token 比 [CI] | 费用比 [CI] | 费用比·不计缓存 | 耗时比 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        power_notes, time_notes = [], []
        base_counts = Counter((tid, sha) for tid, sha, _ in base)
        miss_usage_notes = []
        cluster_warn = []
        ratio_warn = []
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
            # only_a 是仅候选臂有，即基准臂缺失；only_b 反之。
            MISS[arm] = (len(common), n_only_b, n_only_a)
            pair_sets.append(common_set)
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
            checks = comparison_conditions({arm: A, a.base: B}, common_set, stage_records=stage_records)
            wall_issues, _ = checks
            issues = design_issues(A, B, common_set, requested, hosts[arm], hosts[a.base],
                                   config, arm, a.base, a.baseline, excluded, checks=checks)
            aligned, gaps = complete_repeats(common_set, A, B, config, arm, a.base, requested, a.baseline, excluded)
            issues.extend(gaps)
            if a.margin != plan["margin"]:
                issues.append("报告采用的非劣界与预定计划不同")
            if a.conf < .95 or a.min_items < MIN_NI_ITEMS or a.min_clusters < MIN_NI_CLUSTERS:
                issues.append("放宽默认置信水平或最小样本门槛，仅供探索")
            issues.extend(baseline_issues)
            if issues:
                design_notes.append(f"{arm} 对 {a.base}：" + "；".join(issues) + "。仅报告观测分差。")
            # 费用/token 只在「两臂都记到了完整账」的同版本题上比：漏记按 0 元入账会把比值拉偏（P0-6）
            ccom_set = billed_items(aligned, A, B)
            cost_sets.append(ccom_set)
            ccom = [t for t in common if t in ccom_set]
            Aok = {k: v for k, v in A.items() if k[:2] in ccom_set}
            Bok = {k: v for k, v in B.items() if k[:2] in ccom_set}
            ca = per_item(Aok, lambda r: r["usage"]["cost"])
            cb = per_item(Bok, lambda r: r["usage"]["cost"])
            miss_cost = len(common) - len(ccom)
            if miss_cost > 0:
                miss_usage_notes.append(f"{arm} 有 {miss_cost}/{len(common)} 题缺记账或遍次不齐，已从 token/费用比中剔除")
            tok = lambda r: token_total(r["usage"])
            ta = per_item(Aok, tok)
            tb = per_item(Bok, tok)
            # 一道题任一遍墙钟缺失，整题不参与耗时比；不影响独立可核的费用或正确率。
            timed_items = aligned - {k[:2] for rows in (A, B) for k, r in rows.items()
                                     if not wall_available(r)}
            if wall_issues:
                timed_items.clear()
            wa = per_item({k: v for k, v in A.items() if k[:2] in timed_items}, lambda r: r["wall_s"])
            wb = per_item({k: v for k, v in B.items() if k[:2] in timed_items}, lambda r: r["wall_s"])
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
            lo, hi = bootstrap(acc_items, lambda s: sum(x[0] - x[1] for x in s) / len(s) * 100, conf=decision_conf)
            by_cluster = defaultdict(list)
            cluster_task_diffs = defaultdict(lambda: defaultdict(list))
            for item, cluster in paired_clusters(common, A, B).items():
                by_cluster[cluster].append((pa[item], pb[item]))
                cluster_task_diffs[cluster][item[0]].append(pa[item] - pb[item])
            n_clusters = len(by_cluster)
            clo_c, chi_c = bootstrap_clusters(list(by_cluster.values()), conf=decision_conf)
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
                    power["power_display"] = f"{estimate:.2f}"
                    power_notes.append(f"> 题级功效（{arm} 对 {a.base}）：假设 {len(common)} 道配对题相互独立，"
                                       f"{arm} 每题 {arm_range[0]}–{arm_range[1]} 遍，{a.base} 每题 {base_range[0]}–{base_range[1]} 遍，"
                                       f"在 {CONF:.0%} 置信水平、界限 {a.margin:g} 分、真实 Δ=0 时，估计功效约为 **{estimate:.2f}**"
                                       f"（{sample_size.APPROX_NOTE}）。\n")
                if a.interim:
                    ni = "期中诊断，不下结论"
                elif issues:
                    ni = "设计不一致，不下结论"
                elif len(common) < a.min_items or n_clusters < a.min_clusters:
                    ni = "样本不足，不下结论"
                    sample_warn.append(f"{arm} 只有 {len(common)} 道配对题、{n_clusters} 个独立簇（门槛 {a.min_items} 题 / "
                                        f"{a.min_clusters} 簇），小样本下 bootstrap 区间偏窄、误判率偏高，只看方向，不判非劣效。")
                elif clears_margin(lo, a.margin) and clears_margin(clo_c, a.margin):
                    ni = "是"
                elif clears_margin(lo, a.margin):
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
            b, c, mp = sign_test_by_cluster(cluster_task_diffs)
            tok_info = cost_info = None
            if cost_items:
                tr = ratio(sum(x[2] for x in cost_items), sum(x[3] for x in cost_items))
                tlo, thi, tok_info = bootstrap_ratio(cost_items, lambda x: x[2], lambda x: x[3])
                cr = ratio(sum(x[0] for x in cost_items), sum(x[1] for x in cost_items))
                clo, chi, cost_info = bootstrap_ratio(cost_items, lambda x: x[0], lambda x: x[1])
                for _label, _info, _upper in (("token", tok_info, thi), ("费用", cost_info, chi)):
                    if _info and (_info["positive_over_zero"] or _info["zero_over_zero"]):
                        ratio_warn.append(f"{arm} 对 {a.base} 的{_label}比值 bootstrap："
                                          f"{ratio_draw_warning(_info, _upper)}")
                na = per_item(Aok, lambda r: r["usage"].get("cost_nocache", 0))
                nb = per_item(Bok, lambda r: r["usage"].get("cost_nocache", 0))
                nr = ratio(sum(na.values()), sum(nb.values()))  # 敏感性：缓存命中率可能受“谁先跑同一前缀”影响
            else:
                tr = tlo = thi = cr = clo = chi = nr = float("nan")
            wr = ratio(sum(wa.values()), sum(wb.values()))
            if not wall_issues and len(timed_items) != len(common):
                warn_time = f"{arm} 对 {a.base}：耗时比仅覆盖遍次对齐且墙钟完整的 {len(timed_items)}/{len(common)} 题。"
                time_notes.append(warn_time)
            report_data["paired"].append({
                "arm": arm, "power": power, "n_items": len(acc_items), "n_clusters": n_clusters,
                "outcomes": paired_outcomes(aligned, pa, pb),
                "cost_n_items": len(ccom), "wall_n_items": len(timed_items),
                "decision_conf": decision_conf, "design_issues": issues,
                "delta_pp": round(d, 2), "item_ci": [_jnum(round(lo, 2)), _jnum(round(hi, 2))],
                "cluster_ci": [_jnum(round(clo_c, 2)), _jnum(round(chi_c, 2))],
                "non_inferior": ni, "mcnemar_b": b, "mcnemar_c": c, "mcnemar_p": mp, "mcnemar_unit": "cluster",
                "tok_ratio": _jnum(round(tr, 4)), "tok_ci": [_jnum(round(tlo, 4)), _jnum(round(thi, 4))],
                "cost_ratio": _jnum(round(cr, 4)), "cost_ci": [_jnum(round(clo, 4)), _jnum(round(chi, 4))],
                "tok_ci_info": tok_info, "cost_ci_info": cost_info,
                "cost_nocache_ratio": _jnum(round(nr, 4)), "wall_ratio": _jnum(round(wr, 4)),
            })
            cells = report_data["paired"][-1]
            cells.update(delta_display=f"{d:+.1f}", item_ci_display=f"[{lo:+.1f}, {hi:+.1f}]",
                         cluster_ci_display=f"[{clo_c:+.1f}, {chi_c:+.1f}]" if math.isfinite(clo_c) else "-",
                         mcnemar_p_display=_fmt_p(mp),
                         cost_nocache_display=f"{nr:.2f}" if math.isfinite(nr) else "-",
                         wall_display="不可比" if wall_issues else f"{wr:.2f}" if math.isfinite(wr) else "-")
            for key, point, lower, upper, info in (("tok", tr, tlo, thi, tok_info), ("cost", cr, clo, chi, cost_info)):
                interval = _ratio_interval(lower, upper)
                shown = f"{point:.2f}" if math.isfinite(point) else "+∞" if info and info["positive_over_zero"] else "-"
                cells[key + "_ratio_display"] = shown
                cells[key + "_ci_display"] = interval
                cells[key + "_display"] = f"{shown} {interval}" if shown != "-" else "-"
            L.append(f"| {arm} | {len(acc_items)} ({n_clusters}) | {cells['delta_display']} | "
                     f"{cells['item_ci_display']} | {cells['cluster_ci_display']} | {ni} | "
                     f"{b}/{c}, p={cells['mcnemar_p_display']} | {cells['tok_display']} | {cells['cost_display']} | "
                     f"{cells['cost_nocache_display']} | {cells['wall_display']} |")
        if report_data["paired"]:
            L.append("\n### 逐题通过率分布\n")
            L.append("只统计遍次对齐的题，每题计一次。运行失败按错计。两臂全对或全错的题仍参与主终点。"
                     "大量同分时，区间可能很窄，需同时核对题库是否仍有区分度。\n")
            L.append("| 候选臂 | 对齐题 | 双方全对 | 双方全错 | 同率且部分通过 | 候选更高 | 基准更高 |")
            L.append("|---|---:|---:|---:|---:|---:|---:|")
            for pair in report_data["paired"]:
                counts = pair["outcomes"]
                L.append(f"| {pair['arm']} | {counts['n']} | {counts['both_perfect']} | {counts['both_zero']} | "
                         f"{counts['mixed_tie']} | {counts['higher']} | {counts['lower']} |")
        for note in design_notes + time_notes + ratio_warn:
            warn(note)
        same_pairs = all(s == pair_sets[0] for s in pair_sets) and not absent
        same_billing = all(s == cost_sets[0] for s in cost_sets) and not absent
        same_runs = (all(set(m) == set(base) for m in res.values()) and not absent and not rubric_warn
                     and not design_notes)
        report_data["meta"].update(same_paired_items=same_pairs, same_billed_items=same_billing, same_runs=same_runs)
        if not same_pairs or not same_billing or not same_runs:
            warn("各臂的设计核对未通过或记账覆盖不同。配对表逐臂与基准取交集，评分卡取所有有成绩臂的共同题；不要直接横向排名。")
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
            warn("记账剔除提示：" + "；".join(miss_usage_notes) + "。")
        # 题级功效只描述标称水平，不模拟整组决策。
        L.append(f"\n> **读法提示**：唯一的主终点是**配对 Δ正确率**（按题等权）：题级与簇级 {level} bootstrap 区间下限都 > −{a.margin:g} 分、"
                 f"且配对题 ≥ {a.min_items}、独立簇 ≥ {a.min_clusters}，设计一致且非期中诊断时才判「非劣效：是」。主终点按候选臂数控制多重比较。"
                 "token/费用/耗时比、按独立簇符号检验（同一题的多遍/多版本先合并，再按簇聚合）、分维度表和评分卡的综合分与各能力轴都是**描述性**的，"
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
        L.append("耗时归因仅汇总墙钟和所有请求都有时长的运行。本地耗时为各次尝试的运行时间减去 API 耗时的估算，包含工具之外的开销。\n")
        L.append("| 臂 | 轮次 P50/P90 | 工具调用 P50/P90 | 工具/轮 | 首轮静态输入 P50 | 峰值上下文 P50/P90 | 疑似压缩 (正确率) | 计时覆盖 | API 耗时 h | 本地耗时 h (占比 / P50) |")
        L.append("|---|---|---|---|---|---|---|---|---|---|")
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
                f"{comp_cell} | {dg['timed_runs']}/{dg['n_runs']} | {api_cell} | {loc_cell} |"
            )
        if any(dg["tool_turns"] for dg in diag_by_arm.values()):
            L.append("\n每轮工具调用批量只统计代理观测到的完整 2xx 单选响应。分母为携带工具调用的响应数，"
                     "分子为一次发出至少两个调用的响应数。执行是否重叠还取决于执行器，PTC 单次调用也可能内部并发。\n")
            L.append("| 臂 | 多调用响应 / 工具响应 | 比例 | 单次最多调用 |")
            L.append("|---|---:|---:|---:|")
            for arm, dg in diag_by_arm.items():
                if dg["tool_turns"]:
                    L.append(f"| {arm} | {dg['multi_tool_turns']} / {dg['tool_turns']} | "
                             f"{dg['multi_tool_rate']:.1%} | {dg['max_tool_batch']} |")
                else:
                    L.append(f"| {arm} | — | — | — |")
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
        missing_dim = sum(1 for v in res.values() for r in v.values() if dimension_label(r) == UNCLASSIFIED_DIMENSION)
        if missing_dim:
            warn(f"有 {missing_dim} 条可计分记录缺少 dimension 字段（旧账本/极简账本），分维度汇总归入「{UNCLASSIFIED_DIMENSION}」；记录不完整，仅描述。")
        dims = sorted({dimension_label(r) for v in res.values() for r in v.values()})
        L.append("| 维度 | " + " | ".join(f"{arm} 正确率 / 费用{CUR}" for arm in sorted(res)) + " |")
        L.append("|---|" + "---|" * len(res))
        for dim in dims:
            cells = []
            drow = {"dimension": dim, "arms": {}}
            for arm in sorted(res):
                rs = [r for r in res[arm].values() if dimension_label(r) == dim]
                if rs:
                    apct = sum(r["pass"] for r in rs) / len(rs) * 100
                    u_rs = [r for r in rs if not r.get("usage_missing")]
                    cst = sum(r["usage"].get("cost", 0) for r in u_rs) if u_rs else None
                    partial_d = 0 < len(u_rs) < len(rs)
                    cstr = "-" if cst is None else (f"{cst:.2f} ({len(u_rs)}/{len(rs)})" if partial_d else f"{cst:.2f}")
                    drow["arms"][arm] = {
                        "n": len(rs), "acc_pct": round(apct, 2), "acc_display": f"{apct:.0f}%",
                        "acc_1f_display": f"{apct:.1f}%",
                        "cost": round(cst, 4) if cst is not None else None,
                        "cost_display": cstr,
                        "usage_ok": len(u_rs), "cost_partial": partial_d,
                    }
                    cells.append(f"{drow['arms'][arm]['acc_display']} / {cstr}")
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
        if dg.get("session_partial_runs"):
            warning = (f"臂 {arm} 有 {dg['session_partial_runs']} 次运行的会话事件日志读取不完整（截断/损坏或超限），"
                       "会话侧统计覆盖可能不足。")
            report_data["meta"]["warnings"].append(warning)
            L.append(f"\n> ⚠ {warning}\n")
        if dg.get("untrusted_fields"):
            fields = "、".join(f"{k}×{v}" if v > 1 else k for k, v in sorted(dg["untrusted_fields"].items()))
            warning = f"臂 {arm} 的以下事件级诊断值来自 agent 可写会话目录（不可信，仅作参考）：{fields}。"
            report_data["meta"]["warnings"].append(warning)
            L.append(f"\n> ⚠ {warning}\n")
    txt = "\n".join(L) + "\n"
    print(txt)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(txt)
    if a.json_out:
        with open(a.json_out, "w", encoding="utf-8") as f:
            dump_json(report_data, f, indent=1)


if __name__ == "__main__":
    main()
