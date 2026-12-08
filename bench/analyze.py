#!/usr/bin/env python3
"""汇总与统计检验：把各臂的判分结果和记账代理日志合起来，输出对比报告（Markdown）。

用法：python analyze.py --runs runs --base std --margin 5
只用标准库。核心思路（通俗版见 docs/设计.md 第 4 节）：
  * 配对：同一道题在两个臂上比，题目难易的差异被抵消，只剩“插件带来的差别”。
  * 正确率差 Δ：先把每题的多次重复取平均，再对“题”做 10000 次 bootstrap 重抽样，得到 95% 置信区间。
  * 非劣效：如果 Δ 的 95% 区间下限 > −margin（默认 −5 分），就判“正确率不比标准差”。
  * McNemar 精确检验：只看“一边对一边错”的配对（同题同第几次），检验两边是否有系统性差别。
  * 省钱：token/费用比值（臂 ÷ 标准）同样用按题 bootstrap 给区间。
"""
import argparse, glob, json, math, os, random, sys
from collections import defaultdict

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import events as _events, suites  # noqa: E402

PRICE_DEFAULT = {"cache_hit": 0.04, "cache_miss": 2.0, "output": 8.0}  # v1.7.4：元/百万 tokens（deepseek-flash 高峰价）
CUR = "¥"


def load_price(path):
    """读 config 里的价表；兼容旧的 pricing_usd_per_mtok（换算成人民币）。"""
    global CUR
    p = dict(PRICE_DEFAULT)
    if path and os.path.exists(path):
        c = json.load(open(path, encoding="utf-8"))
        CUR = "¥" if (c.get("currency") or "CNY").upper() == "CNY" else "$"
        tbl = c.get("pricing_cny_per_mtok")
        if not tbl and c.get("pricing_usd_per_mtok"):
            cur_upper = (c.get("currency") or "CNY").upper()
            fx = float(c["fx_usd_cny"]) if c.get("fx_usd_cny") is not None else (7.0 if cur_upper == "CNY" else 1.0)
            tbl = {k: (v * fx if isinstance(v, (int, float)) else v) for k, v in c["pricing_usd_per_mtok"].items()}
        if tbl:
            p = {k: v for k, v in tbl.items() if not k.startswith("_")}
    return p


BLOCKED = {}
_SEEN = {}  # v1.7.6：去重用（arm, task, rep）→ 最新记录
TOKEN_KEYS = (
    "prompt_tokens", "completion_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
    "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
)


def load(runs, price, platform=None):
    BLOCKED.clear()
    _SEEN.clear()
    res = defaultdict(dict)  # arm -> (task, rep) -> rec
    for p in glob.glob(os.path.join(runs, "results_*.jsonl")):
        for l in open(p, encoding="utf-8"):
            r = json.loads(l)
            # 先按平台过滤再去重：否则后跑的 Linux 记录会在去重期覆盖同格的 Windows 记录，导致 --platform windows 丢样
            if platform and (r.get("host") or "unknown") != platform:
                continue
            # leak_suspect：运行中读到过答案/题号的痕迹。README 承诺「出现即判失败」，
            # 但原来只标记不剔除，读到答案的样本照样进配对（通常还只污染一侧 → 系统性偏差）。
            if r.get("status") in ("leak_blocked", "dry") or r.get("graded") is False or r.get("leak_suspect"):
                # 启动前自检拦下 / dry-run / 没判分的：没有有效答卷，不计入正确率比较（健康度表里另计）
                BLOCKED[r["arm"]] = BLOCKED.get(r["arm"], 0) + 1; continue
            key = (r["arm"], r["task_id"], r["rep"])
            # v1.7.6：同一格出现多条记录时（续跑、文件被复制过）取时间戳最新的一条，别让 glob 顺序决定结果
            if key in _SEEN and float(r.get("ts") or 0) < float(_SEEN[key].get("ts") or 0):
                continue
            _SEEN[key] = r
            res[r["arm"]][(r["task_id"], r["rep"])] = r
    use = defaultdict(lambda: defaultdict(float))  # tag -> metric
    req_seq = defaultdict(list)  # tag -> [(ts, prompt_tok, dur_s)]
    for p in glob.glob(os.path.join(runs, "usage_*.jsonl")):
        for l in open(p, encoding="utf-8"):
            try:
                u = json.loads(l)
            except Exception:
                continue
            if not u.get("tag"):
                continue
            m = use[u["tag"]]
            dur = float(u.get("dur_s") or 0.0)
            m["requests"] += 1
            m["api_s"] += dur
            m["tool_calls"] += u.get("tool_calls", 0) or 0
            # 区分「记到了请求/耗时」与「记到了真实 token」：只有 HTTP 200+耗时却缺 token 字段时不能当 0 元入账
            has_tok = any(isinstance(u.get(k), (int, float)) for k in TOKEN_KEYS)
            st_code = u.get("status")
            is_ok_http = (st_code is None) or (isinstance(st_code, (int, float)) and 200 <= int(st_code) < 300)
            if has_tok:
                m["usage_ok_requests"] += 1
                hit = u.get("prompt_cache_hit_tokens", u.get("cache_read_input_tokens", 0)) or 0
                miss = u.get("prompt_cache_miss_tokens")
                if miss is None:
                    miss = max(0, (u.get("prompt_tokens") or u.get("input_tokens") or 0) - (hit if "prompt_tokens" in u else 0)
                               + (u.get("cache_creation_input_tokens") or 0))  # Anthropic 口径：写缓存的部分单列，按未命中计
                out = u.get("completion_tokens", u.get("output_tokens", 0)) or 0
                m["hit"] += hit; m["miss"] += miss; m["out"] += out
                m["reasoning"] += u.get("reasoning_tokens", 0) or 0
                m["cost"] += (hit * price["cache_hit"] + miss * price["cache_miss"] + out * price["output"]) / 1e6
                m["cost_nocache"] += ((hit + miss) * price["cache_miss"] + out * price["output"]) / 1e6  # 敏感性：假设缓存全没命中
                req_seq[u["tag"]].append((float(u.get("ts") or 0.0), float(hit + miss), dur))
            elif is_ok_http:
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
    for arm in res:
        for k, r in res[arm].items():
            u = use.get(r["tag"])
            # 代理没记到 token（含「记了请求但 2xx 缺 token 字段」）≠ 花了 0 元：保留 requests/api_s，但标记 usage_missing 从费用比剔除
            r["usage"] = dict(u) if u else {}
            r["usage_missing"] = (u is None) or (u.get("usage_ok_requests", 0) == 0) or (u.get("usage_missing_requests", 0) > 0)
            # v1.3：旧版结果记录（v1.1/v1.2）里没有 tool_stats 时，若 _logs/<rid>/ 还在则自动补算一次
            ev = r.get("events")
            if (not isinstance(ev, dict) or "tool_stats" not in ev) and r.get("rid"):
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
    for (tid, rep), r in recs.items():
        d[tid].append(key(r))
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
    if not agg:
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
    local_list = [max(0.0, float(r.get("wall_s") or 0.0) - r["usage"].get("api_s", 0.0))
                  for r in with_req if r["usage"].get("api_s", 0.0) > 0]
    wall_with_api = sum(float(r.get("wall_s") or 0.0) for r in with_req if r["usage"].get("api_s", 0.0) > 0)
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
    for r in rs:
        ev = r.get("events") if isinstance(r.get("events"), dict) else {}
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
        "tool_stats": tool_stats,
        "has_event_tools": bool(ev_tool_calls or pruned_count or real_comp_events or llm_retries),
    }


def build_disagreement_rows(res, base_name):
    """提取各臂相对基准臂有分歧的逐题结构化诊断列表（供 disagreements.md 与 report.html 共享）。"""
    B = res.get(base_name) or {}
    out = {}
    for arm in sorted(res):
        if arm == base_name:
            continue
        A = res[arm]
        common = sorted({t for t, _ in A} & {t for t, _ in B})
        rows = []
        for tid in common:
            ars = [v for (t, _), v in A.items() if t == tid]
            brs = [v for (t, _), v in B.items() if t == tid]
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
                "cluster": suites.cluster_of(tid),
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
    for r in recs.values():
        for k, v in r["usage"].items():
            tot[k] += v
        tot["wall"] += r["wall_s"]
    return n, acc, tot


def _jnum(v):
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    return v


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
    ap.add_argument("--baseline", default=None, help="加载冻结的基线快照 JSON 作为基准臂（见 bench/snapshot.py）")
    ap.add_argument("--disagreements", default=None, help="导出分歧题诊断 Markdown 文件路径")
    ap.add_argument("--json-out", default=None, help="导出结构化汇总 JSON（供 bench/html_report.py 渲染交互式报告）")
    a = ap.parse_args()
    global CONF
    CONF = a.conf
    price = load_price(a.config)
    res = load(a.runs, price, platform=a.platform); L = []
    baseline_notes = []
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
            "platform_filter": a.platform,
            "batch_filter": a.batch,
            "suite_filter": a.suite,
            "baseline_notes": baseline_notes,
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
        "power": None,
        "sensitivity": [],
        "missing": [],
        "diagnostics": {},
        "dimensions": [],
        "disagreements": {},
    }
    if a.baseline:
        import snapshot as _snap
        snap_meta, snap_recs = _snap.load_snapshot(a.baseline)
        b_arm = snap_meta.get("arm") or a.base
        if b_arm in res:
            baseline_notes.append(f"基线快照 `{os.path.basename(a.baseline)}` 覆盖了当前 runs 中的 `{b_arm}`（共 {len(snap_recs)} 条）")
        else:
            baseline_notes.append(f"使用冻结基线快照 `{os.path.basename(a.baseline)}` 作为 `{b_arm}`（{snap_meta.get('n_tasks')} 题，创建于 {snap_meta.get('created_at')}，sha={snap_meta.get('suite_sha256')}）")
        res[b_arm] = snap_recs
        if os.path.exists(a.config):
            _c0 = json.load(open(a.config, encoding="utf-8"))
            if snap_meta.get("model") and _c0.get("model") and snap_meta["model"] != _c0["model"]:
                baseline_notes.append(f"⚠ 基线快照模型（{snap_meta['model']}）与当前 config（{_c0['model']}）不一致")
            if snap_meta.get("dsh_version") and _c0.get("dsh_version_pin") and _c0["dsh_version_pin"] not in str(snap_meta["dsh_version"]):
                baseline_notes.append(f"⚠ 基线快照 DSH 版本（{snap_meta['dsh_version']}）与当前 config（{_c0['dsh_version_pin']}）不一致")
    suite_set = suites.load_suite(a.suite)["task_set"] if a.suite else None
    # 按平台 / 题批 / 套件过滤。没有 host 字段的旧记录记为 unknown；没有 batch 字段的题记为 base
    batch_of = {}
    mf = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "manifest", "manifest.jsonl")
    if os.path.exists(mf):
        for l in open(mf, encoding="utf-8"):
            t = json.loads(l); batch_of[t["task_id"]] = t.get("batch") or "base"
    for arm in list(res):
        res[arm] = {k: r for k, r in res[arm].items()
                    if (not a.platform or (r.get("host") or "unknown") == a.platform)
                    and (not a.batch or batch_of.get(k[0], "base") == a.batch)
                    and (suite_set is None or k[0] in suite_set)}
        if not res[arm]:
            del res[arm]
    hosts = {arm: sorted({r.get("host") or "unknown" for r in rs.values()}) for arm, rs in res.items()}
    report_data["meta"]["hosts"] = hosts
    L.append(f"# 对比报告（置信水平 {CONF:.0%}）\n")
    for note in baseline_notes:
        L.append(f"> {note}\n")
    setup = os.path.join(os.path.dirname(os.path.abspath(a.runs)), "runs", "_setup", "setup.json")
    if os.path.exists(setup):
        _dver = json.load(open(setup, encoding="utf-8")).get("dsh_version", "?")
        report_data["meta"]["dsh_version"] = _dver
        L.append(f"DSH 版本：{_dver}\n")
    if os.path.exists(a.config):  # v1.7.3：报告头写清“哪条路、哪个模型”，免得把 wb 路由的数据当官方 1017 看
        _c = json.load(open(a.config, encoding="utf-8"))
        _route = _c.get("llm_provider") or "deepseek"
        report_data["meta"].update({
            "route": _route,
            "upstream": _c.get("upstream"),
            "model": _c.get("model"),
            "model_version_expected": _c.get("model_version_expected"),
        })
        L.append("路线：" + _route + "（upstream " + str(_c.get("upstream")) + "）；模型 " + str(_c.get("model")) +
                 "；期望版本 " + str(_c.get("model_version_expected")) + "\n")
        if _route == "wb":
            _w = ("wb 路由下 model 与 model_version_expected 只能是网关的模型 id，版本漂移检测弱于官方路线；"
                  "费用列按 DeepSeek 官方单价从 token 重算，各臂之间可比，绝对金额不是账单。")
            report_data["meta"]["warnings"].append(_w)
            L.append(f"> 注意：{_w}\n")
    L.append("平台：" + "；".join(f"{arm} {'/'.join(h)}" for arm, h in sorted(hosts.items()))
             + ("" if not a.platform else f"（已过滤：只看 {a.platform}）")
             + ("" if not a.batch else f"；题批：{a.batch}")
             + ("" if not a.suite else f"；套件：{a.suite}") + "\n")
    if len({tuple(h) for h in hosts.values()}) > 1 or any(len(h) > 1 for h in hosts.values()):
        _pw = ("各臂的运行平台不一致或混了多个平台。DSH 桌面端（Windows）与 WSL 在编程题上的得分本身就有差距，"
               "混在一起比会把平台差异算成插件差异。请用 --platform 分开出报告。")
        report_data["meta"]["warnings"].append(_pw)
        L.append(f"> ⚠ {_pw}\n")
    L.append("## 运行健康度\n")
    L.append("| 臂 | 正常结束 | 超时 | 非零退出 | 判分器报错 | 疑似偷看答案 | 代理没记到 token | 自检拦下未跑 |")
    L.append("|---|---|---|---|---|---|---|---|")
    for arm in sorted(res):
        rs = list(res[arm].values())
        hrow = {
            "arm": arm,
            "ok": sum(r["status"] == "ok" for r in rs),
            "timeout": sum(r["status"] == "timeout" for r in rs),
            "exit_nonzero": sum(str(r["status"]).startswith("exit") for r in rs),
            "grader_error": sum("grader_error" in (r.get("detail") or {}) for r in rs),
            "leak_suspect": sum(bool(r.get("leak_suspect", False)) for r in rs),
            "usage_missing": sum(bool(r.get("usage_missing", not r["usage"].get("requests"))) for r in rs),
            "blocked": BLOCKED.get(arm, 0),
        }
        report_data["health"].append(hrow)
        L.append(f"| {arm} | {hrow['ok']} | {hrow['timeout']} | "
                 f"{hrow['exit_nonzero']} | {hrow['grader_error']} | "
                 f"{hrow['leak_suspect']} | {hrow['usage_missing']} | {hrow['blocked']} |")
    L.append("\n## 各臂总览\n")
    L.append("| 臂 | 次数 | 正确率 | 缓存命中 tok | 未命中 tok | 输出 tok | 估算费用 " + CUR + " | 总耗时 h | 工具调用 | API 请求 | 每答对一题费用 " + CUR + " | 输出占费用 |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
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
    for arm in sorted(res):
        n, acc, t = summarize(res[arm]); correct = sum(r["pass"] for r in res[arm].values())
        out_share = (t["out"] * price.get("output", 8) / 1e6) / max(t["cost"], 1e-9) * 100
        report_data["overview"].append({
            "arm": arm, "n": n, "correct": int(correct), "acc_pct": round(acc * 100, 2),
            "hit_m": round(t["hit"] / 1e6, 4), "miss_m": round(t["miss"] / 1e6, 4), "out_m": round(t["out"] / 1e6, 4),
            "cost": round(t["cost"], 4), "wall_h": round(t["wall"] / 3600, 4),
            "tool_calls": int(t["tool_calls"]), "requests": int(t["requests"]),
            "cost_per_correct": round(t["cost"] / max(correct, 1), 6),
            "output_cost_pct": round(out_share, 1),
        })
        L.append(f"| {arm} | {n} | {acc*100:.1f}% | {t['hit']/1e6:.2f}M | {t['miss']/1e6:.2f}M | {t['out']/1e6:.2f}M | "
                 f"{t['cost']:.2f} | {t['wall']/3600:.2f} | {int(t['tool_calls'])} | {int(t['requests'])} | {t['cost']/max(correct,1):.4f} | "
                 f"{out_share:.0f}% |")
    if FLOOR:
        L.append("\n> **扣猜测地板后的净正确率**（只对选择题按选项数扣：4 选项扣 25%，10 选项扣 10%；其它题型不变）\n")
        L.append("| 臂 | 原始正确率 | 平均地板 | 净正确率 |")
        L.append("|---|---|---|---|")
        for _arm in sorted(res):
            _rs = res[_arm]
            _n, _acc, _t = summarize(_rs)
            _f = sum(FLOOR.get(_r.get("task_id"), 0.0) for _r in _rs.values()) / max(len(_rs), 1)
            _net = (_acc - _f) / max(1 - _f, 1e-9)
            report_data["net_accuracy"].append({
                "arm": _arm, "raw_pct": round(_acc * 100, 2),
                "floor_pct": round(_f * 100, 2), "net_pct": round(_net * 100, 2),
            })
            L.append(f"| {_arm} | {_acc*100:.1f}% | {_f*100:.1f}% | {_net*100:.1f}% |")
    base = res.get(a.base)
    if base:
        L.append(f"\n## 与「{a.base}」的配对比较（非劣效界限 −{a.margin:g} 分）\n")
        L.append(f"| 臂 | 配对题数(簇数) | Δ正确率(分) | 题级 {CONF:.0%} CI | 簇级 {CONF:.0%} CI | 非劣效? | McNemar b/c, p | 总 token 比 [CI] | 费用比 [CI] | 费用比·不计缓存 | 耗时比 |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        power_ctx = None
        miss_usage_notes = []
        cluster_warn = []
        for arm in sorted(res):
            if arm == a.base:
                continue
            A, B = res[arm], base
            _na, _nb = len({t for t, _ in A}), len({t for t, _ in B})
            MISS[arm] = (len({t for t, _ in A} & {t for t, _ in B}), _na - len({t for t, _ in A} & {t for t, _ in B}), _nb - len({t for t, _ in A} & {t for t, _ in B}))
            common = sorted({t for t, _ in A} & {t for t, _ in B})
            pa = per_item({k: v for k, v in A.items() if k[0] in common}, lambda r: r["pass"])
            pb = per_item({k: v for k, v in B.items() if k[0] in common}, lambda r: r["pass"])
            # 费用/token 只在「两臂都记到了账」的题上比：漏记按 0 元入账会把比值拉偏（P0-6）
            Aok = {k: v for k, v in A.items() if k[0] in common and not v.get("usage_missing")}
            Bok = {k: v for k, v in B.items() if k[0] in common and not v.get("usage_missing")}
            ccom = sorted({t for t, _ in Aok} & {t for t, _ in Bok})
            ca = per_item({k: v for k, v in Aok.items() if k[0] in ccom}, lambda r: r["usage"].get("cost", 0))
            cb = per_item({k: v for k, v in Bok.items() if k[0] in ccom}, lambda r: r["usage"].get("cost", 0))
            miss_cost = len(common) - len(ccom)
            if miss_cost > 0:
                miss_usage_notes.append(f"{arm} 有 {miss_cost}/{len(common)} 题缺记账，已从 token/费用比中剔除")
            tok = lambda r: sum(r["usage"].get(k, 0) for k in ("hit", "miss", "out"))
            ta = per_item({k: v for k, v in Aok.items() if k[0] in ccom}, tok)
            tb = per_item({k: v for k, v in Bok.items() if k[0] in ccom}, tok)
            wa = per_item({k: v for k, v in A.items() if k[0] in common}, lambda r: r["wall_s"])
            wb = per_item({k: v for k, v in B.items() if k[0] in common}, lambda r: r["wall_s"])
            acc_items = [(pa[t], pb[t]) for t in common]
            cost_items = [(ca[t], cb[t], ta[t], tb[t]) for t in ccom]
            if not acc_items:
                continue
            power_ctx = (common, pb, A)
            d = sum(x[0] - x[1] for x in acc_items) / len(acc_items) * 100
            lo, hi = bootstrap(acc_items, lambda s: sum(x[0] - x[1] for x in s) / len(s) * 100)
            by_cluster = defaultdict(list)
            for t in common:
                by_cluster[suites.cluster_of(t)].append((pa[t], pb[t]))
            n_clusters = len(by_cluster)
            clo_c, chi_c = bootstrap_clusters(list(by_cluster.values()))
            if lo > -a.margin and clo_c > -a.margin:
                ni = "是"
            elif lo > -a.margin:
                ni = "仅题级(簇未过)"
                cluster_warn.append(f"`{arm}` 题级下限 {lo:+.1f} > −{a.margin:g}，但按 {n_clusters} 个独立簇重抽后下限为 {clo_c:+.1f}，需谨防同模板题过度加权")
            else:
                ni = "未能证明"
            # R4：超时/非零退出按答错进分母，而「工具面更慢」更容易撞超时 —— 单出一行「仅正常结束」做敏感性对照（按题聚合再 bootstrap）
            _okk = [k for k in A if k in B and k[0] in common
                    and str(A[k].get("status")) == "ok" and str(B[k].get("status")) == "ok"]
            if _okk:
                _pa2 = per_item({k: A[k] for k in _okk}, lambda r: r["pass"])
                _pb2 = per_item({k: B[k] for k in _okk}, lambda r: r["pass"])
                _t2 = sorted(_pa2)
                _it = [(_pa2[t], _pb2[t]) for t in _t2]
                _d2 = sum(q[0] - q[1] for q in _it) / len(_it) * 100
                _l2, _h2 = bootstrap(_it, lambda s: sum(q[0] - q[1] for q in s) / len(s) * 100)
                SENS.append((arm, len(_t2), len(_okk), _d2, _l2, _h2, len(common) - len(_t2)))
            b = sum(1 for k in A if k in B and A[k]["pass"] and not B[k]["pass"])
            c = sum(1 for k in A if k in B and not A[k]["pass"] and B[k]["pass"])
            if cost_items:
                tr = sum(x[2] for x in cost_items) / max(sum(x[3] for x in cost_items), 1e-9)
                tlo, thi = bootstrap(cost_items, lambda s: sum(x[2] for x in s) / sum(x[3] for x in s))
                cr = sum(x[0] for x in cost_items) / max(sum(x[1] for x in cost_items), 1e-9)
                clo, chi = bootstrap(cost_items, lambda s: sum(x[0] for x in s) / sum(x[1] for x in s))
                na = per_item({k: v for k, v in Aok.items() if k[0] in ccom}, lambda r: r["usage"].get("cost_nocache", 0))
                nb = per_item({k: v for k, v in Bok.items() if k[0] in ccom}, lambda r: r["usage"].get("cost_nocache", 0))
                nr = sum(na.values()) / max(sum(nb.values()), 1e-9)  # v1.5 敏感性：缓存命中率可能受“谁先跑同一前缀”影响
            else:
                tr = tlo = thi = cr = clo = chi = nr = float("nan")
            wr = sum(wa.values()) / max(sum(wb.values()), 1e-9)
            mp = mcnemar_exact(b, c)
            report_data["paired"].append({
                "arm": arm, "n_items": len(acc_items), "n_clusters": n_clusters,
                "delta_pp": round(d, 2), "item_ci": [_jnum(round(lo, 2)), _jnum(round(hi, 2))],
                "cluster_ci": [_jnum(round(clo_c, 2)), _jnum(round(chi_c, 2))],
                "non_inferior": ni, "mcnemar_b": b, "mcnemar_c": c, "mcnemar_p": round(mp, 4),
                "tok_ratio": _jnum(round(tr, 4)), "tok_ci": [_jnum(round(tlo, 4)), _jnum(round(thi, 4))],
                "cost_ratio": _jnum(round(cr, 4)), "cost_ci": [_jnum(round(clo, 4)), _jnum(round(chi, 4))],
                "cost_nocache_ratio": _jnum(round(nr, 4)), "wall_ratio": _jnum(round(wr, 4)),
            })
            tok_cell = f"{tr:.2f} [{tlo:.2f}, {thi:.2f}]" if cost_items else "-"
            cost_cell = f"{cr:.2f} [{clo:.2f}, {chi:.2f}]" if cost_items else "-"
            nr_cell = f"{nr:.2f}" if cost_items else "-"
            L.append(f"| {arm} | {len(acc_items)} ({n_clusters}) | {d:+.1f} | [{lo:+.1f}, {hi:+.1f}] | [{clo_c:+.1f}, {chi_c:+.1f}] | {ni} | "
                     f"{b}/{c}, {mp:.3f} | {tok_cell} | {cost_cell} | {nr_cell} | {wr:.2f} |")
        for w in cluster_warn:
            report_data["meta"]["warnings"].append(w)
            L.append(f"\n> ⚠ 簇级警示：{w}\n")
        if miss_usage_notes:
            L.append("\n> 记账剔除提示：" + "；".join(miss_usage_notes) + "。\n")
        # 读法提示（P3-4）与功效（P2-5）：区间没做多重比较校正；功效按实际题数与遍数现算。
        L.append(f"\n> **读法提示**：每条轴各自一个 {CONF:.0%} 区间，未做多重比较校正（多条轴同看时族错误率明显高于 5%）；判据以「综合分」为主，其余轴当描述。\n")
        if power_ctx:
            try:
                import sample_size as _ss
                _common, _pb, _A = power_ctx
                _ps = [_pb[t] for t in _common]
                _reps = max([len({k[1] for k in _A if k[0] == t}) or 1 for t in _common] or [1])
                _pw = _ss.power(_ps, _reps, a.margin / 100.0, sims=300)
                report_data["power"] = {"n_items": len(_common), "reps": _reps, "margin": a.margin, "power": round(_pw, 3)}
                L.append(f"> 功效：按当前 {len(_common)} 道配对题、r={_reps}、margin={a.margin:g} 分，真实 Δ=0 时「证明非劣效」的把握约 **{_pw:.2f}**。把握不足 0.8 时，「未能证明非劣效」不能读成「掉分了」（见审计 R9）。\n")
            except Exception as _ex:
                L.append(f"> 功效：估算不可用（{_ex!r}）\n")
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
        if any(dg["has_event_tools"] for dg in diag_by_arm.values()):
            L.append("\n## 工具级耗时、裁切返工与真实压缩归因\n")
            L.append("| 臂 | 事件工具调用 | 事件工具总耗时 s | 工具错误 | 裁切次数 (字数/tok) | 裁切后返工 (返工率) | 真实压缩 (耗时 s / 正确率) | LLM 重试 |")
            L.append("|---|---:|---:|---:|---|---|---|---|")
            for arm in sorted(diag_by_arm):
                dg = diag_by_arm[arm]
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
                    cst = sum(r["usage"].get("cost", 0) for r in rs)
                    drow["arms"][arm] = {"n": len(rs), "acc_pct": round(apct, 2), "cost": round(cst, 4)}
                    cells.append(f"{apct:.0f}% / {cst:.2f}")
                else:
                    cells.append("-")
            report_data["dimensions"].append(drow)
            L.append(f"| {dim} | " + " | ".join(cells) + " |")
        report_data["disagreements"] = build_disagreement_rows(res, a.base)
        if a.disagreements:
            open(a.disagreements, "w", encoding="utf-8").write(build_disagreements_md(res, a.base))
    else:
        for arm in sorted(res):
            report_data["diagnostics"][arm] = diagnostics(res[arm])
    txt = "\n".join(L) + "\n"
    print(txt)
    if a.out:
        open(a.out, "w", encoding="utf-8").write(txt)
    if a.json_out:
        open(a.json_out, "w", encoding="utf-8").write(json.dumps(report_data, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()