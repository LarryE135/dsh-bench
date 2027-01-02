#!/usr/bin/env python3
"""多维能力评分卡：包含 11 个能力轴，按各臂实际覆盖的轴计分，画成雷达图 + “相对标准”的分差图，并输出表格。

用法：
    python scorecard.py --runs runs --base std --out scorecard            # 生成 scorecard.png / .md / .json
    python scorecard.py --runs runs --weighting difficulty --pre runs_pre # 难度加权版（必须给预跑结果）
    python scorecard.py --runs runs --adjust holm                         # 各轴 Δ 做 Holm 多重比较校正
    python scorecard.py --demo --out demo                                  # 用模拟数据看图长什么样
依赖：matplotlib（画图）；其余只用标准库。中文字体自动找 微软雅黑/黑体/苹方/Noto CJK，也可 --font 指定字体文件。

定位：报告的唯一主终点是 analyze.py 的配对 Δ正确率（题级 + 簇级）。评分卡的综合分与各轴都是描述性的。

算法（通俗版见 docs/design.md 与 docs/calibration-workflow.md）：
  1. 题目得分 s(i,臂) = 该题 r 次重复里答对的比例（0~1）。
  2. 轴分 A(k,臂) = 轴 k 内各题得分的加权平均 ×100。权重默认都为 1；
     难度加权时 w_i = 0.5 + (1 − p_i)，p_i 是标准臂预跑时该题答对率（与报告同一口径过滤，且题目指纹要对得上）——
     简单题权重 0.5（仍计分，作防退化底座），最难题 1.5。
  3. 轴分区间：在轴内对“题”做 bootstrap（2000 次），取 --conf 水平的分位。
  4. 维度分 = 该维度下各轴分的等权平均；综合分 = 本次有题的内置维度分的等权平均（不按题数加权）。
     完整 v2-core 覆盖 4 个内置维度时每维各 25%；某批题只覆盖部分内置维度时，只在有题的维度间等权
     （例如 plugin-stress 只有「编程」「日常办公」两维时各 50%），没有题的维度不参与、也不按 0 计。
     --suite-dir 挂载的外部套件单列一行，不并入综合分（只有外部套件、没有内置维度时，综合分就是外部套件分）。
  5. 相对标准：Δ轴分 = A(k,臂) − A(k,标准)，用“配对” bootstrap（同一批题同时重抽）给题级区间，另给按独立题簇重抽的簇级区间；
     --adjust holm/bonferroni 时给出校正后的 p 值（H0：Δ=0），区间放宽到 Bonferroni 水平；默认不校正并在报告中标明。
     非劣效参考线取 --margin（默认读 config 的 margin）。
  6. 性价比指数 = (综合分_臂 / 综合分_标准) ÷ (平均每题费用_臂 / 平均每题费用_标准)；>1 表示同样的钱买到更多正确率。
"""
import argparse, itertools, math, os, random, sys
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import suites  # noqa: E402

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass

AXES = [  # (轴名, 所属维度, 判定函数：根据 task_id 前缀)
    ("算法编程", "编程", "code-lcb-"),
    ("工程编程", "编程", "code-poly-"),
    ("多文件工程", "编程", "code-repo-"),
    ("表格处理", "日常办公", "office-ssb-"),
    ("文件办公", "日常办公", "office-self-"),
    ("批量管线", "日常办公", "pipe-batch-"),
    ("知识问答", "知识", "know-"),
    ("长文阅读", "长任务注意力", "long-lb2-"),
    ("仓库检索", "长任务注意力", "long-needle-"),
    ("长链路执行", "长任务注意力", "long-chain-"),
    ("跨文件重建", "长任务注意力", "long-evidence-"),
]
DIMS = ["编程", "日常办公", "知识", "长任务注意力"]
EXTERNAL = "外部套件"
SEED = 20261103


def axis_of(tid):
    if tid.startswith("code-algo-"):
        return "算法编程"
    for name, dim, pre in AXES:
        if tid.startswith(pre):
            return name
    return None


def _key_tid(k):
    return k[0] if isinstance(k, tuple) else k


def item_scores(recs, versioned=False):
    d = defaultdict(list)
    for r in recs:
        k = (r["task_id"], str(r["task_sha"]) if r.get("task_sha") else None) if versioned else r["task_id"]
        d[k].append(1.0 if r["pass"] else 0.0)
    return {t: sum(v) / len(v) for t, v in d.items()}


def _w(w, i):
    # 版本化评分时权重按 (task_id, task_sha) 取，预跑的指纹对不上就按 1（审计 S-16）
    return w[i] if i in w else w.get(_key_tid(i), 1.0) if not isinstance(i, tuple) else 1.0


def wmean(items, s, w):
    den = sum(_w(w, i) for i in items)
    return 100 * sum(s[i] * _w(w, i) for i in items) / den if den else float("nan")


def _quantiles(v, conf):
    from analyze import percentile_interval
    return percentile_interval(v, conf)


def adjust_pvalues(pvals, method, family_size=None):
    """多重比较校正（下游 #11 / 审计 S-05）。pvals: {轴: p}；method: none / holm / bonferroni。"""
    m = max(len(pvals), family_size or 0)  # missing tests count as p=1
    if method == "none" or m == 0:
        return dict(pvals)
    if method == "bonferroni":
        return {k: min(1.0, p * m) for k, p in pvals.items()}
    out, run = {}, 0.0
    for i, (k, p) in enumerate(sorted(pvals.items(), key=lambda kv: (kv[1], kv[0]))):
        run = max(run, min(1.0, (m - i) * p))
        out[k] = run
    return out


def _cluster_groups(items, clusters):
    groups = defaultdict(list)
    for it in items:
        cluster = (clusters or {}).get(it) or suites.cluster_of(_key_tid(it))
        groups[cluster].append(it)
    return [groups[k] for k in sorted(groups)]


def _flip_p(groups, sa, sb, weights):
    """零假设：各独立簇内两臂标签可交换。每次整簇翻转，分母（权重总和）不变。"""
    effects = [math.fsum((sa[k] - sb[k]) * _w(weights, k) for k in group) for group in groups]
    effects = [v for v in effects if v]
    target = abs(math.fsum(effects))
    if not target:
        return 1.0

    def extreme(signs):
        value = abs(math.fsum(sign * v for sign, v in zip(signs, effects)))
        return value >= target or math.isclose(value, target, rel_tol=1e-12)

    n = len(effects)
    if n <= 16:
        return sum(extreme(s) for s in itertools.product((-1, 1), repeat=n)) / (2 ** n)
    # Monte Carlo 加一修正，避免有限抽样给出 p=0。
    rng = random.Random(SEED + 2)
    draws = 9999
    hits = sum(extreme(rng.choices((-1, 1), k=n)) for _ in range(draws))
    return (1 + hits) / (draws + 1)


def compute(scores, weights, base, n_boot=2000, conf=0.95, adjust="none", margin=5.0, clusters=None, external=False, family=None, blocked=()):
    """scores: arm -> {task_or_(task,sha): s}；返回轴分/区间/Δ/维度分/综合分。
    综合分只由本次有题的内置维度等权平均（完整四维时各 25%；只覆盖部分维度时按实际有题的维度等权，不按题数加权）；
    外部套件单列在 external，不并入综合分（审计 S-16）。
    Δ 区间默认 conf 水平、不校正；adjust=holm/bonferroni 时区间放宽到 Bonferroni 水平 1−(1−conf)/(轴数×候选臂数)，
    并给出校正后的 p 值（独立簇双侧符号翻转检验）。"""
    rng = random.Random(SEED)
    empty = {"axes": {}, "dims": {}, "overall": {}, "delta": {}, "n_items": {}, "external": {}}
    if not scores:
        print("  评分卡跳过：还没有任何判分结果")
        return empty
    common = set.intersection(*(set(v) for v in scores.values())) if len(scores) > 0 else set()  # 空输入不再 TypeError
    if not common:
        print("  评分卡跳过：没有任何一道同版本题（task_id + task_sha 一致）是各臂都跑过的")
        return empty
    by_axis = defaultdict(list)
    sort_key = lambda x: (_key_tid(x), (x[1] or "") if isinstance(x, tuple) else "")
    for t in sorted(common, key=sort_key):
        axis = EXTERNAL if external else axis_of(_key_tid(t)) or EXTERNAL
        by_axis[axis].append(t)
    out = {"axes": {}, "axes_display": {}, "dims": {}, "dims_display": {}, "overall": {}, "overall_display": {},
           "delta": {}, "n_items": {a: len(v) for a, v in by_axis.items()},
           "external": {}, "delta_info": {}}
    boots = {arm: defaultdict(list) for arm in scores}
    for a, items in by_axis.items():
        for arm in scores:
            val = wmean(items, scores[arm], weights)
            out["axes"].setdefault(arm, {})[a] = val
            out["axes_display"].setdefault(arm, {})[a] = f"{val:.1f}"
        for _ in range(n_boot):  # 同一组重抽题号同时用于所有臂 → 配对
            samp = [items[rng.randrange(len(items))] for _ in items]
            for arm in scores:
                boots[arm][a].append(wmean(samp, scores[arm], weights))
    out["ci"] = {arm: {a: _quantiles(v, conf) for a, v in boots[arm].items()} for arm in scores}
    m_axes = len(by_axis)
    candidates = (set(family or ()) | set(scores)) - {base}
    n_tests = m_axes * len(candidates) if base in scores else 0
    delta_conf = conf if adjust == "none" else 1 - (1 - conf) / max(n_tests, 1)
    out["adjust"] = {"method": adjust, "n_axes": m_axes, "n_tests": n_tests, "conf": conf,
                     "delta_conf": delta_conf, "margin": margin, "p_method": "cluster_sign_flip"}
    grouped = {a: _cluster_groups(items, clusters) for a, items in by_axis.items()}
    pvals = {}
    for arm in scores:
        dims = {}
        for dname in DIMS:
            vals = [out["axes"][arm][a] for a, dd, _ in AXES if dd == dname and a in out["axes"][arm]]
            if vals:
                dims[dname] = sum(vals) / len(vals)
        out["dims"][arm] = dims
        out["dims_display"][arm] = {dname: f"{val:.1f}" for dname, val in dims.items()}
        if EXTERNAL in by_axis:
            out["external"][arm] = out["axes"][arm][EXTERNAL]
        # 内置维度与外部套件同时存在时，综合分只看内置 4 维度，外部套件单列；只有外部套件时综合分就是它本身
        if dims:
            out["overall"][arm] = sum(dims.values()) / len(dims)
        else:
            out["overall"][arm] = out["external"].get(arm, float("nan"))
        out["overall_display"][arm] = f"{out['overall'][arm]:.1f}" if math.isfinite(out["overall"][arm]) else "-"
        out["overall_basis"] = "builtin_dims" if dims else ("external" if arm in out["external"] else "none")
        if base in scores and arm != base:
            diffs = {a: [x - y for x, y in zip(boots[arm][a], boots[base][a])] for a in by_axis}
            out["delta"][arm] = {}
            out["delta_info"][arm] = {}
            for a, dv in diffs.items():
                d = out["axes"][arm][a] - out["axes"][base][a]
                ci = _quantiles(dv, delta_conf)
                groups = grouped[a]
                pvals[arm, a] = _flip_p(groups, scores[arm], scores[base], weights)
                out["delta"][arm][a] = (d, ci)
                out["delta_info"][arm][a] = {
                    "delta": d, "ci": ci, "n_clusters": len(groups), "p": pvals[arm, a],
                    "cluster_ci": _cluster_ci(groups, scores[arm], scores[base], weights, n_boot, delta_conf)}
    valid = {key: p for key, p in pvals.items() if key[0] not in blocked}
    for (arm, a), p in adjust_pvalues(valid, adjust, n_tests).items():
        out["delta_info"][arm][a]["p_adj"] = p
    return out


def _cluster_ci(groups, sa, sb, weights, n_boot, conf):
    """与主报告使用相同题簇；簇少于 2 个不估计区间。"""
    if len(groups) < 2:
        return None
    rng = random.Random(SEED + 1)
    vals = []
    for _ in range(n_boot):
        samp = [it for _ in groups for it in groups[rng.randrange(len(groups))]]
        vals.append(wmean(samp, sa, weights) - wmean(samp, sb, weights))
    return _quantiles(vals, conf)


def find_font(path=None):
    from matplotlib import font_manager as fm
    if path:
        fm.fontManager.addfont(path); return fm.FontProperties(fname=path).get_name()
    for name in ("Microsoft YaHei", "SimHei", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", "Noto Sans CJK JP", "Source Han Sans SC", "WenQuanYi Micro Hei", "WenQuanYi Zen Hei", "Arial Unicode MS"):
        if any(f.name == name for f in fm.fontManager.ttflist):
            return name
    return None


def plot(res, base, out_png, font=None, title="DSH-Bench 多维能力评分卡", cost=None):
    adj = res.get("adjust") or {}
    margin = float(adj.get("margin", 5.0))
    dconf = float(adj.get("delta_conf", 0.95))
    import math
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fam = find_font(font)
    if fam:
        plt.rcParams["font.family"] = fam
    else:
        print("! 没找到中文字体，图里的中文会显示成方框。用 --font 指定一个 .ttf/.otf/.ttc 字体文件即可。")
    plt.rcParams["axes.unicode_minus"] = False
    arms = list(res["axes"])
    known = [a for a, _, _ in AXES if a in res["axes"][arms[0]]]
    extra = [a for a in res["axes"][arms[0]] if a not in known]
    axes = known + extra
    # 每个臂一种颜色；未登记的臂名自动从下面这组色板里取，改臂不用改代码
    colors = {"std": "#7f7f7f", "ptc": "#ff7f0e"}
    palette = ["#1f77b4", "#d62728", "#2ca02c", "#8c564b", "#9467bd", "#17becf", "#e377c2", "#bcbd22"]
    for i, a in enumerate(arms):
        colors.setdefault(a, palette[i % len(palette)])
    fig = plt.figure(figsize=(14, 6.6), dpi=150)
    if len(axes) == 1:
        # 单轴闭合的两点完全重合，按臂分行显示，零分和并列分也能读。
        axis = axes[0]
        ax = fig.add_subplot(1, 2, 1)
        for i, arm in enumerate(arms):
            value = res["axes"][arm][axis]
            ax.barh(i, value, color=colors[arm], height=.52)
            ax.text(value - 2 if value >= 15 else value + 2, i, f"{value:.1f}", va="center",
                    ha="right" if value >= 15 else "left", color="white" if value >= 15 else "#333")
        ax.set_yticks(range(len(arms)), arms)
        ax.set_ylim(len(arms) - .5, -.5)
        ax.set_xlim(0, 100)
        ax.set_title(f"{axis} 得分（n={res['n_items'][axis]}，描述性）", fontsize=12)
    else:
        ax = fig.add_subplot(1, 2, 1, polar=True)
        ax.set_theta_offset(math.pi / 2); ax.set_theta_direction(-1)  # 第一个轴在正上方，顺时针排列
        ang = [2 * math.pi * i / len(axes) for i in range(len(axes))] + [0]
        for arm in arms:
            v = [res["axes"][arm][a] for a in axes]; v += v[:1]
            c = colors.get(arm); ls = "--" if arm == base else "-"
            ax.plot(ang, v, ls, color=c, lw=2, label=f"{arm}  综合 {res['overall'][arm]:.1f}（描述性）")
            ax.fill(ang, v, color=c, alpha=0.06 if arm == base else 0.10)
        ax.set_xticks(ang[:-1]); ax.set_xticklabels([f"{a}\n(n={res['n_items'][a]})" for a in axes], fontsize=10)
        ax.set_ylim(0, 100); ax.set_yticks([20, 40, 60, 80, 100]); ax.set_yticklabels(["20", "40", "60", "80", "100"], fontsize=7, color="#888")
        ax.set_rlabel_position(360 / len(axes) / 2); ax.tick_params(axis="x", pad=14)
        ax.set_title("各能力轴得分（0–100）", pad=22, fontsize=12)
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.17), ncol=2, fontsize=9, frameon=False)
    bx = fig.add_subplot(1, 2, 2)
    # 只有单臂数据时 res["delta"] 里没有该臂，原来会 KeyError 把整张评分卡画崩
    others = [a for a in arms if a != base and a in res["delta"]]; h = 0.8 / max(len(others), 1)
    for j, arm in enumerate(others):
        ys = [i + (j - (len(others) - 1) / 2) * h for i in range(len(axes))]
        labelled = False
        for a, y in zip(axes, ys):
            val, ci = res["delta"][arm][a]
            if ci and all(isinstance(x, (int, float)) and math.isfinite(x) for x in ci):
                bx.errorbar([val], [y], xerr=[[val - ci[0]], [ci[1] - val]], fmt="o", color=colors.get(arm),
                            capsize=3, ms=5, lw=1.4, label=(None if labelled else arm))
            else:
                bx.plot([val], [y], "o", color=colors.get(arm), ms=5, label=(None if labelled else arm))
            labelled = True
    bx.axvline(0, color="#444", lw=1); bx.axvline(-margin, color="#d62728", lw=1, ls=":", label=f"非劣效界限 −{margin:g}（仅参考，主终点见报告）")
    bx.set_yticks(range(len(axes))); bx.set_yticklabels(axes); bx.set_ylim(len(axes) - 0.5, -0.5)
    method = adj.get("method", "none")
    caption = "p 值用 Holm 校正，区间取 Bonferroni 水平" if method == "holm" else ADJUST_LABEL[method]
    bx.set_xlabel(f"分差（分）  点为估计值，横线为 {dconf:.1%} 区间\n{caption}", fontsize=9)
    bx.set_title(f"各轴相对 {base} 的变化", fontsize=12); bx.grid(axis="x", alpha=.3)
    bx.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), ncol=4, fontsize=9, frameon=False)
    if cost:
        try:
            import analyze as _an
            _cur = _an.CUR
        except Exception:
            _cur = ""
        txt = "   ".join(
            f"{a}: 费用×{cost[a].get('cost_ratio_display', format(cost[a]['cost_ratio'], '.2f') if cost[a].get('cost_ratio') is not None else '不可估计')}  性价比 "
            + (f"{cost[a]['value_index']:.2f}" if cost[a].get("value_index") is not None else "-")
            for a in others if a in cost) + "　（单位 %s；费用比只算两臂都记到账的题，漏记不计）" % _cur
        fig.text(0.5, 0.015, txt, ha="center", fontsize=9, color="#333")
    fig.suptitle(title, fontsize=14, y=0.99)
    fig.tight_layout(rect=(0, 0.04, 1, 0.96)); fig.savefig(out_png); plt.close(fig)


def table_md(res, base, cost=None):
    arms = list(res["axes"])
    conf = res.get("adjust", {}).get("conf", .95)
    L = ["| 能力轴 | 题数 | " + " | ".join(f"{a} 分 [{conf * 100:g}%CI]" for a in arms) + " |",
         "|---|---|" + "---|" * len(arms)]
    ordered = [a for a, _, _ in AXES if a in res["axes"][arms[0]]] + [a for a in res["axes"][arms[0]] if a not in {x[0] for x in AXES}]
    for a in ordered:
        L.append(f"| {a} | {res['n_items'][a]} | " + " | ".join(
            ((res.get("axes_display") or {}).get(arm, {}).get(a) or f"{res['axes'][arm][a]:.1f}")
            + (f" [{ci[0]:.0f}, {ci[1]:.0f}]" if (ci := res["ci"][arm][a]) else "")
            for arm in arms) + " |")
    for d in DIMS:
        if all(d not in res["dims"][arm] for arm in arms):  # 该维度这一批没有题：整行不写，避免满屏 nan
            continue
        L.append(f"| **维度：{d}** | | " + " | ".join(
            (res.get("dims_display") or {}).get(arm, {}).get(d) or f"{res['dims'][arm].get(d, float('nan')):.1f}"
            for arm in arms) + " |")
    basis = "外部套件" if res.get("overall_basis") == "external" else f"{len(res['dims'][arms[0]])} 维度等权"
    L.append(f"| **综合分（{basis}，描述性）** | | " + " | ".join(
        f"**{(res.get('overall_display') or {}).get(arm) or format(res['overall'][arm], '.1f')}**" for arm in arms) + " |")
    if res.get("external") and res.get("overall_basis") != "external":
        L.append("| 外部套件（单列，不计入综合分） | | " + " | ".join(
            f"{res['external'][arm]:.1f}" if arm in res["external"] else "-" for arm in arms) + " |")
    if cost:
        label = "标准" if base == "std" else base
        L.append(f"| 费用比（÷{label}） | | " + " | ".join((cost[a].get("cost_ratio_display") or "-") if a in cost else ("1.00" if a == base else "-") for a in arms) + " |")
        if any(cost[a].get("cost_ci_display") for a in cost):
            L.append("| 费用比区间（重抽） | | " + " | ".join((cost[a].get("cost_ci_display") or "-") if a in cost else "-" for a in arms) + " |")
        L.append("| 性价比指数 | | " + " | ".join(
            (f"{cost[a]['value_index']:.2f}" if cost[a].get("value_index") is not None else "-") if a in cost
            else ("1.00" if a == base else "-") for a in arms) + " |")
    adj = res.get("adjust") or {}
    if res.get("delta_info"):
        method = adj.get("method", "none")
        L.append("")
        L.append(f"**各轴相对 `{base}` 的分差**（{ADJUST_LABEL.get(method)}；区间水平 {adj.get('delta_conf', 0.95):.1%}，"
                 f"{adj.get('n_axes', 0)} 条轴，{adj.get('n_tests', 0)} 个候选臂×轴比较；p 值按独立簇双侧符号翻转）")
        L.append("")
        L.append("| 能力轴 | 臂 | Δ(分) | 题级区间 | 簇级区间 | p（簇翻转） | " + ("p 校正后 |" if method != "none" else "p 校正后（未校正）|"))
        L.append("|---|---|---:|---|---|---:|---:|")
        for arm, info in res["delta_info"].items():
            for a in ordered:
                it = info.get(a)
                if not it:
                    continue
                cc = it["cluster_ci"]; ci = it["ci"]
                no_inference = it.get("paired_inference") is False
                ci_txt = (f"[{ci[0]:+.1f}, {ci[1]:+.1f}]" if ci and all(math.isfinite(x) for x in ci)
                          else "不作配对推断" if no_inference else "不可估计")
                cc_txt = (f"[{cc[0]:+.1f}, {cc[1]:+.1f}]" if cc and all(math.isfinite(x) for x in cc)
                          else "不作配对推断" if no_inference else "不可估计")
                p_txt = f"{it['p']:.5g}" if it.get("p") is not None else "-"
                pa_txt = f"{it['p_adj']:.5g}" if it.get("p_adj") is not None else "-"
                L.append(f"| {a} | {arm} | {it['delta']:+.1f} | {ci_txt} | {cc_txt} | {p_txt} | {pa_txt} |")
    L.append("")
    L.append(f"> {READING_NOTE}")
    return "\n".join(L) + "\n"


ADJUST_LABEL = {
    "none": "未做多重比较校正，各轴仅作描述",
    "holm": "Holm 校正控制族错误率（p 值为 Holm 校正后；区间取 Bonferroni 水平，偏保守）",
    "bonferroni": "Bonferroni 校正控制族错误率",
}
READING_NOTE = ("主终点是报告里的配对 Δ正确率（题级 + 簇级 bootstrap，见 report.md）；评分卡的综合分与各轴都是描述性的，"
                "不单独做非劣效判定。多条轴同看时请用 --adjust holm，未校正时不要挑一条「显著」的轴下结论。")


def demo_data():
    """模拟数据，仅用于展示图的样子：不代表任何真实结果。"""
    rng = random.Random(7); tasks = []
    for _, _, pre in AXES:
        n = {"code-lcb-": 15, "code-poly-": 15, "code-repo-": 6, "office-ssb-": 15, "office-self-": 10, "pipe-batch-": 4, "know-": 14, "long-lb2-": 8, "long-needle-": 9, "long-chain-": 8}.get(pre, 5)
        tasks += [f"{pre}{i}" for i in range(n)]
    p = {t: rng.uniform(.15, .98) for t in tasks}
    shift = {"ptc": {"long-chain-": -.06, "long-needle-": -.03}}
    recs = defaultdict(list)
    for arm in ("std", "ptc"):
        for t in tasks:
            q = p[t] + next((v for k, v in shift.get(arm, {}).items() if t.startswith(k)), 0)
            for _ in range(3):
                recs[arm].append({"task_id": t, "pass": rng.random() < q})
    cost = {"ptc": .90}
    return recs, cost


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="runs"); ap.add_argument("--base", help="默认读配置的 base_arm，否则 std")
    ap.add_argument("--out", default="scorecard")
    ap.add_argument("--weighting", choices=["none", "difficulty"], default="none"); ap.add_argument("--pre", default=None)
    ap.add_argument("--pre-experiment", help="难度加权所用的独立预跑实验标识")
    ap.add_argument("--font", default=None); ap.add_argument("--demo", action="store_true")
    ap.add_argument("--platform", default=None, help="只统计某个平台的运行（与 analyze.py 口径一致）")
    ap.add_argument("--batch", default=None, help="只统计某一批题（base / hard2 / plugin_v1 / agent_v2 / agent_v3 / agent_v4 / agent_v5 / agent_v6 / agent_v7，与 analyze.py 口径一致）")
    ap.add_argument("--suite", default=None, help="只统计某个套件的题（与 analyze.py 口径一致）")
    ap.add_argument("--suite-dir", help="只统计与当前题库指纹匹配的成绩")
    ap.add_argument("--experiment", help="选择实验标识，旧记录可用 legacy")
    ap.add_argument("--baseline", default=None, help="加载冻结的基线快照 JSON 作为基准臂")
    ap.add_argument("--config", default=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.json"))
    ap.add_argument("--margin", type=float, default=None, help="非劣效参考线（分）；默认读 config 的 margin，没有则 5")
    ap.add_argument("--conf", type=float, default=0.95, help="区间置信水平（与 analyze.py 的 --conf 对齐）")
    ap.add_argument("--adjust", choices=["none", "holm", "bonferroni"], default="none",
                    help="各轴 Δ 的多重比较校正（默认 none：报告里标明「未校正，仅描述」）")
    a = ap.parse_args()
    if not 0 < a.conf < 1:
        ap.error("--conf 必须在 0 和 1 之间")
    if a.weighting == "difficulty" and not a.pre:
        ap.error("--weighting difficulty 需要 --pre <预跑结果目录>（用标准臂预跑的每题答对率算难度权重）")
    import analyze, outcomes
    config = {} if a.demo else analyze.read_config(a.config)
    with outcomes.grading_scale(config.get("grade_time_scale")):
        return _report(ap, a, config)


def _report(ap, a, config):
    import analyze, integrity
    if a.base is None:
        a.base = config.get("base_arm") or "std"
    if a.margin is None:
        a.margin = config.get("margin", 5)
    if not analyze._nonnegative_number(a.margin) or a.margin > 100:
        ap.error("--margin 必须是 0 到 100 之间的有限百分点数")
    clusters = None
    external = False
    cost_ratio = {}
    cost_pairs = {}
    covered_items = {}
    misaligned_arms = set()
    design_blocks = {}
    run_conditions = {}
    family = set()
    score_conflicts, evidence_conflicts = [], []
    notes = []
    if a.demo:
        recs, cost_ratio = demo_data()
        use_versioned = False
    else:
        price = analyze.load_price(a.config)
        external = bool(a.suite_dir or config.get("suite_dir"))
        scope = analyze.report_scope(a.config, a.suite_dir, a.suite, a.batch, a.platform)
        integrity.require_intact(a.runs)
        snap_meta, snap_v = analyze.load_report(a, price, scope)
        # load() 的同戳冲突只在内存里标记；评分卡也必须读取并传递推断门槛，否则会悄悄给出精确 CI/p。
        score_conflicts = list(analyze.SCORE_CONFLICTS)
        evidence_conflicts = list(analyze.EVIDENCE_CONFLICTS)
        loaded = {arm: dict(vmap) for arm, vmap in analyze.VERSIONED.items()}
        baseline_issues = []
        if a.baseline:
            import snapshot
            baseline_issues = snapshot.inference_issues(snap_meta)
            analyze.check_baseline_environment(loaded, snap_v)
            snap_v, price_note, _ = analyze.reprice_snapshot(snap_meta, snap_v, price, analyze.CUR)
            if price_note:
                notes.append(price_note)
                print(price_note)
            loaded[a.base] = snap_v
            evidence_conflicts.extend(analyze.conflict_info(r) for r in snap_v.values() if r.get("evidence_conflict"))
        loaded = {arm: rows for arm, rows in loaded.items() if rows}
        run_conditions, condition_notes = analyze.run_conditions(loaded)
        notes.extend(condition_notes)
        shared = analyze.compatible_items(*loaded.values())
        clusters = analyze.paired_clusters(shared, *loaded.values())
        if any(len({k[:2] for k in rows}) != len(shared) for rows in loaded.values()):
            notes.append(f"评分卡只比较所有有成绩臂的共同题（{len(shared)} 题），不同于主报告逐臂配对。")
        raw_common = set.intersection(*({(t, sha) for t, sha, _ in rows} for rows in loaded.values())) if loaded else set()
        if raw_common - shared:
            notes.append(f"各臂有 {len(raw_common - shared)} 道题的评分标准不一致，已从评分卡排除")
        recs = {arm: [row for k, row in v.items() if k[:2] in shared] for arm, v in loaded.items()}
        use_versioned = True
        # 与 analyze.py 统一费用比口径（审计 R3 + R2-2）：只在「两臂同版本 (task_id, task_sha) 且都记到完整账」的共同题上按题均值之和求比
        models = {r.get("model") for records in loaded.values() for r in records.values()}
        if len(models - {None}) > 1:
            raise SystemExit("评分卡包含多个模型，请分批生成")
        requested = analyze.requested_items(a.suite, a.batch, a.suite_dir, a.config)
        excluded = defaultdict(list)
        if a.baseline:
            excluded[a.base].extend(r for row in snap_meta.get("excluded", []) if (r := scope(row)) is not None)
        for row in analyze.EXCLUDED:
            excluded[row["arm"]].append(row)
        stage_records = analyze.stage_context(loaded, excluded, snap_meta.get("stage_peers", []) if a.baseline else (), scope)
        family = analyze.comparison_arms(config, loaded, excluded, a.base)
        absent = family - set(loaded)
        if absent:
            notes.append("以下候选臂缺少有效成绩，仍计入多重比较校正。" + "、".join(sorted(absent)))
        B = loaded.get(a.base, {})
        if not B:
            design_blocks.update({name: ["缺少基准臂"] for name in loaded})
            notes.append("缺少基准臂，仅展示观测值。")
        elif len(loaded) == 1:
            import outcomes as _outcomes
            single_issues = _outcomes.quality_issues(B.values())
            wall_issues, request_issues = analyze.comparison_conditions(loaded, stage_records=stage_records)
            single_issues.extend(wall_issues + request_issues)
            hosts_b = {r.get("host") or "unknown" for r in B.values()}
            if len(hosts_b - {"unknown"}) > 1:
                single_issues.append("单臂记录混合了多个平台")
            single_issues.extend(baseline_issues)
            if single_issues:
                design_blocks[a.base] = single_issues
                notes.append(f"单臂 {a.base} 仅展示观测值，不给置信区间。" + "；".join(single_issues))
        for arm, A in loaded.items():
            if arm == a.base or not B:
                continue
            common, sha_mm, _, _ = analyze.pair_versioned(A, B)
            if sha_mm:
                notes.append(f"⚠ 臂 `{arm}` 与 `{a.base}` 有 {len(sha_mm)} 道同题号但 task_sha 不一致，已从评分卡配对中排除")
            pair_common = set(common)
            common_set = shared.intersection(pair_common)
            pair_aligned, pair_gaps = analyze.complete_repeats(pair_common, A, B, config, arm, a.base, requested,
                                                               a.baseline, excluded)
            aligned, _ = analyze.complete_repeats(common_set, A, B, config, arm, a.base, requested,
                                                  a.baseline, excluded)
            hosts_a = {r.get("host") or "unknown" for r in A.values()}
            hosts_b = {r.get("host") or "unknown" for r in B.values()}
            checks = analyze.comparison_conditions({arm: A, a.base: B}, pair_common, stage_records=stage_records)
            issues = analyze.design_issues(A, B, pair_common, requested, hosts_a, hosts_b,
                                           config, arm, a.base, a.baseline, excluded, checks=checks) + pair_gaps
            if len(common_set) < len(pair_common):
                issues.append(
                    f"受其他臂覆盖不全影响，评分卡全臂共同题仅覆盖本配对 {len(common_set)}/{len(pair_common)} 题，"
                    "评分卡不作配对推断（请以主报告逐臂完整配对为准）"
                )
            if a.margin != config.get("margin", 5) or a.conf < .95:
                issues.append("非劣界已更改或置信水平低于默认值")
            issues.extend(baseline_issues)
            if issues:
                design_blocks[arm] = issues
                notes.append(f"{arm} 对 {a.base} 仅展示观测值，不作配对推断。" + "；".join(issues))
            if len(aligned) != len(common_set) or len(pair_aligned) != len(pair_common):
                misaligned_arms.add(arm)
                if common_set != pair_common:
                    notes.append(
                        f"{arm} 与 {a.base} 在逐臂完整配对中有 {len(pair_common) - len(pair_aligned)}/{len(pair_common)} 道题遍次未对齐"
                        f"（全臂共同题中 {len(common_set) - len(aligned)}/{len(common_set)} 题）；"
                        "评分卡仍列出观测分差，但该臂的区间、p 值与性价比不作配对推断。"
                    )
                else:
                    notes.append(f"{arm} 与 {a.base} 有 {len(common_set) - len(aligned)}/{len(common_set)} 道共同题的遍次未对齐或未按计划完成；"
                                 "评分卡仍列出观测分差，但该臂的区间、p 值与性价比不作配对推断。")
            ccom = analyze.billed_items(aligned, A, B)
            if len(ccom) < len(common_set):
                notes.append(f"{arm} 与 {a.base} 的费用比较仅含遍次对齐且各遍记账完整的 {len(ccom)}/{len(common_set)} 题。")
            covered_items[arm] = ccom
            if ccom:
                ca = analyze.per_item({k: v for k, v in A.items() if (k[0], k[1]) in ccom}, lambda r: r["usage"].get("cost", 0))
                cb = analyze.per_item({k: v for k, v in B.items() if (k[0], k[1]) in ccom}, lambda r: r["usage"].get("cost", 0))
                den = sum(cb.values())
                cost_ratio[arm] = (sum(ca.values()) / den) if den > 0 else None
                # 保留逐题配对费用，后面与主报告同用 bootstrap_ratio 检查零分母/无界区间。
                cost_pairs[arm] = [(ca[t], cb[t]) for t in sorted(ccom)]
    weights = {}
    if a.weighting == "difficulty":
        import analyze
        # 审计 S-16：预跑成绩按报告同一口径过滤，并核对题目指纹；指纹对不上的题按权重 1 计并在报告注明
        pre = analyze.pre_pass_rates(a.pre, arm=a.base, experiment=a.pre_experiment,
                                     accepted_shas=scope.accepted_shas if external else None)
        if not pre:
            ap.error("--pre 中没有匹配的有效基准臂成绩")
        if use_versioned:
            weights = {(t, sha): 0.5 + (1 - sum(v) / len(v)) for t, (sha, v) in pre.items() if v}
            items = {k for v in recs.values() for k in ((r["task_id"], str(r["task_sha"]) if r.get("task_sha") else None) for r in v)}
            stale = sorted({t for t, sha in items if (t, sha) not in weights and t in pre})
            if stale:
                notes.append(f"{len(stale)} 道题的预跑指纹与当前题目不一致，难度权重按 1 计：" + "、".join(stale[:5]))
        else:
            weights = {t: 0.5 + (1 - sum(v) / len(v)) for t, (sha, v) in pre.items() if v}
    rank = ["std", "ptc"]
    order = sorted(recs, key=lambda x: (x != a.base, rank.index(x) if x in rank else 9, x))
    scores = {arm: item_scores(recs[arm], versioned=use_versioned) for arm in order}  # 标准臂放第一列
    res = compute(scores, weights, a.base, conf=a.conf, adjust=a.adjust, margin=a.margin,
                  clusters=clusters, external=external, family=family, blocked=design_blocks)
    if not res["axes"]:
        for n in notes:
            print(f"  {n}")
        return 1
    # 主报告因同格同戳成绩冲突拒绝对该臂的正式结论；评分卡必须同样抑制全部配对推断。
    conflict_arms = set()
    for c in score_conflicts:
        notes.append(f"⚠ 臂 {c['arm']} 的 {c['task_id']}（第 {c['rep']} 遍）有 {c['n_records']} 条同格、同时间戳记录但评分矛盾"
                     f"（{' / '.join(c['scores'])}）；无法确定应采信哪条。评分卡仅稳定展示观测值，"
                     "不对涉及该冲突臂的区间、p 值或性价比作正式推断。")
        if c["arm"] == a.base:
            if a.base in scores:
                conflict_arms.add(a.base)
            conflict_arms.update(x for x in scores if x != a.base)
        elif c["arm"] in scores:
            conflict_arms.add(c["arm"])
    for c in evidence_conflicts:
        if "用量归属" in c["kinds"] and c["arm"] in scores:
            notes.append(f"⚠ 臂 {c['arm']} 的 {c['task_id']}（第 {c['rep']} 遍）同格、同时间戳且同成绩，但用量 tag 不同"
                         f"（{' / '.join(c['usage_tags'])}）；无法确定费用归属，该格已从费用比较与性价比中剔除。")
        if "耗时证据" in c["kinds"] and c["arm"] in scores:
            notes.append(f"臂 {c['arm']} 的 {c['task_id']}（第 {c['rep']} 遍）同戳并列的耗时证据不同；评分卡不使用耗时字段，"
                         "该格已由主报告从耗时比与 API/本地耗时诊断中剔除。")
    suppressed_inference = misaligned_arms | conflict_arms | set(design_blocks)
    if not a.demo:
        others = set(scores) - {a.base}
        for name in scores:
            if name in suppressed_inference or (name == a.base and others and not (others - suppressed_inference)):
                res["ci"][name] = {axis: None for axis in res["ci"][name]}
    for arm in sorted(suppressed_inference):
        reason = ("misaligned" if arm in misaligned_arms else
                  "score_conflict" if arm in conflict_arms else "design_issues")
        if arm in misaligned_arms and arm in conflict_arms:
            reason = "misaligned+score_conflict"
        for info in (res.get("delta_info") or {}).get(arm, {}).values():
            info.update({"ci": None, "cluster_ci": None, "p": None, "p_adj": None, "paired_inference": False,
                         "inference_blocked_by": reason})
        for _ax, (d, _ci) in list((res.get("delta") or {}).get(arm, {}).items()):
            res["delta"][arm][_ax] = (d, None)
    def finite_num(x):
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else None
    cost = {}
    if a.demo:  # 示例数据只有演示用的费用倍率，不做重抽推断。
        for arm, cr in cost_ratio.items():
            if arm in scores and a.base in scores and cr > 0 and res["overall"][a.base] > 0:
                cost[arm] = {"cost_ratio": cr, "cost_ratio_display": f"{cr:.2f}", "value_index": res["overall"][arm] / res["overall"][a.base] / cr,
                             "n_items": sum(res["n_items"].values())}
    for arm, cr in ({} if a.demo else cost_ratio).items():
        if a.base not in scores or arm not in scores:
            continue
        pairs = cost_pairs.get(arm, [])
        if not pairs:
            continue  # 缺记账/遍次不齐，已由覆盖说明解释；没有可比的费用样本。
        if arm in suppressed_inference:
            cost[arm] = {"cost_ratio": finite_num(cr), "cost_ratio_display": f"{cr:.2f}" if cr is not None else "-",
                         "cost_ci": None, "cost_ci_info": None, "cost_ci_display": "-", "value_index": None,
                         "n_items": len(pairs)}
            continue
        lo, hi, info = analyze.bootstrap_ratio(pairs, lambda pair: pair[0], lambda pair: pair[1], conf=a.conf)
        paired_scores = res["overall"]
        if arm in covered_items:
            items = covered_items[arm]
            subset = {name: {key: scores[name][key] for key in items} for name in (arm, a.base)}
            paired_scores = compute(subset, weights, a.base, n_boot=1, conf=a.conf, margin=a.margin,
                                    clusters=clusters, external=external)["overall"]
        base_score = paired_scores[a.base]
        nonfinite_draws = info["positive_over_zero"] + info["zero_over_zero"]
        if info["zero_over_zero"]:
            ci_display = "不可估计（重抽含 0/0）"
        else:
            ci_display = analyze._ratio_interval(lo, hi)
        if cr is None:
            ratio_display = "+∞" if info["positive_over_zero"] else "不可估计" if info["zero_over_zero"] else "-"
        else:
            ratio_display = f"{cr:.2f}"
        if nonfinite_draws:
            notes.append(f"⚠ {arm} 对 {a.base} 的费用比值 bootstrap：{analyze.ratio_draw_warning(info, hi)}"
                         "性价比指数不作推断。")
        value_index = (paired_scores[arm] / base_score / cr) if (
            arm not in suppressed_inference and base_score > 0 and cr is not None and cr > 0
            and not nonfinite_draws) else None
        cost[arm] = {"cost_ratio": finite_num(cr), "cost_ratio_display": ratio_display,
                     "cost_ci": [finite_num(lo), finite_num(hi)], "cost_ci_info": info,
                     "cost_ci_display": ci_display, "value_index": value_index,
                     "n_items": len(covered_items[arm]) if arm in covered_items else sum(res["n_items"].values())}
        if value_index is None and arm not in suppressed_inference:
            if nonfinite_draws:
                why = "费用比值的重抽样本包含 +∞ 或 0/0"
            elif cr is None:
                why = "基准费用合计为 0，费用比不可估计"
            elif cr == 0 or base_score <= 0:
                why = "配对基准得分为 0" if base_score <= 0 else "候选费用为 0"
            else:
                why = "费用比不可用"
            notes.append(f"{arm} 的费用比按 {ratio_display} 展示；性价比指数因{why}不可定义，显示为 -。")
    os.makedirs(os.path.dirname(os.path.abspath(a.out)) or ".", exist_ok=True)
    title = "DSH-Bench 多维能力评分卡" + ("（模拟数据示例，非真实结果）" if a.demo else "")
    try:  # matplotlib 是可选依赖：没装也要出 md/json，不能让报告整份失败
        plot(res, a.base, a.out + ".png", a.font, title, cost)
    except ImportError as ex:
        print(f"! 没装 matplotlib，跳过图片（表格照样输出）：{ex}")
    md = table_md(res, a.base, cost)
    note_md = "".join(f"> {n}\n\n" for n in notes)
    open(a.out + ".md", "w", encoding="utf-8").write(
        f"# {title}\n\n权重：{a.weighting}；多重比较：{ADJUST_LABEL[a.adjust]}；区间水平 {a.conf:.0%}；"
        f"非劣效参考线 −{a.margin:g} 分\n\n{note_md}" + md)
    import analyze as _an
    with open(a.out + ".json", "w", encoding="utf-8") as f:
        _an.dump_json({"result": res, "cost": cost, "weighting": a.weighting, "notes": notes,
                       "score_conflicts": score_conflicts, "evidence_conflicts": evidence_conflicts,
                       "inference_suppressed_arms": sorted(suppressed_inference), "design_issues": design_blocks,
                       "run_conditions": run_conditions,
                       "comparison_arms": sorted(family),
                       "adjust": a.adjust, "adjust_label": ADJUST_LABEL[a.adjust], "conf": a.conf, "margin": a.margin,
                       "reading_note": READING_NOTE}, f, indent=1)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
