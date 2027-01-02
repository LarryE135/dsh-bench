#!/usr/bin/env python3
"""样本量/重复次数估算（模拟法）：给定每题的“答对概率”分布，算出在不同题数 n、重复次数 r 下，
证明“非劣效（Δ 下限 > −margin）”的把握（统计功效）。

两种用法：
  python sample_size.py                       # 用设计阶段的假设分布（见 docs/design.md 第 4 节）
  python sample_size.py --pre runs_pre --arm std   # 读取含待评作答的完整预跑账本
假设两臂真实正确率相同（Δ=0），这是“插件不掉分”时我们能否把它证明出来的概率。
"""
import argparse, json, random, statistics, sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(errors="replace")
    except Exception:
        pass


def prior(n, rng):
    """设计阶段假设：35% 稳定会做(p≈0.9-1)，40% 时对时错(p 0.3-0.9)，25% 偏难(p 0.05-0.3)。"""
    ps = []
    for _ in range(n):
        u = rng.random()
        ps.append(rng.uniform(.9, 1) if u < .35 else rng.uniform(.3, .9) if u < .75 else rng.uniform(.05, .3))
    return ps


# 功效估计的最小样本（审计 S-01）：题太少或只跑 1 遍时，观测通过率只能是 0/1，任何代入式估计都不可信。
MIN_POWER_ITEMS = 20
MIN_POWER_REPS = 2
APPROX_NOTE = ("基于预跑观测的近似：每题通过率按 Jeffreys 平滑 (k+0.5)/(n+1) 代入，未反映其不确定性，"
               "也没有模拟簇级判定，不作为样本量决策依据")


def jeffreys(k, n):
    """Jeffreys 先验 Beta(½,½) 下的后验均值。不再把观测 p̂ 当真值：r=1 时 p̂∈{0,1}，
    两臂模拟差恒为 0、标准差为 0，功效必然算成 1.00（审计 S-01 / 下游 #2）。"""
    return (k + .5) / (n + 1)


def power_skip_reason(n_items, min_reps):
    """样本太小时返回不估计功效的原因（中文），否则 None。"""
    if n_items < MIN_POWER_ITEMS:
        return f"配对题只有 {n_items} 道（少于 {MIN_POWER_ITEMS} 道），样本太小，功效不可估"
    if min_reps < MIN_POWER_REPS:
        return f"每题只跑了 {min_reps} 遍（少于 {MIN_POWER_REPS} 遍），单遍通过率只有 0/1，功效不可估"
    return None


def power(ps, r, margin, sims=2000, delta=0.0, seed=1):
    return design_power([(p, r, r) for p in ps], margin, sims, delta, seed)


def design_power(design, margin, sims=2000, delta=0.0, seed=1, conf=.95):
    """Each item supplies its baseline success probability and observed repeats in both arms."""
    rng = random.Random(seed)
    n = len(design)
    hit = 0
    critical = statistics.NormalDist().inv_cdf((1 + conf) / 2)
    for _ in range(sims):
        d = []
        for p, arm_reps, base_reps in design:
            q = min(1, max(0, p + delta))
            a = sum(rng.random() < q for _ in range(arm_reps)) / arm_reps
            b = sum(rng.random() < p for _ in range(base_reps)) / base_reps
            d.append(a - b)
        m = statistics.fmean(d); se = statistics.pstdev(d) / n ** .5
        hit += (m - critical * se) > -margin
    return hit / sims


if __name__ == "__main__":
    # 精简测试包按清单校验目录。导入 suites 等本地模块前禁止写入 __pycache__。
    sys.dont_write_bytecode = True
    ap = argparse.ArgumentParser()
    source = ap.add_mutually_exclusive_group()
    source.add_argument("--pre", help="预跑目录（推荐，含待评作答），或只读指定成绩文件的 glob")
    ap.add_argument("--arm", help="--pre 中的基准臂")
    ap.add_argument("--suite-dir", help="用原题库复核 --pre 中旧办公题的指纹别名")
    ap.add_argument("--experiment", help="--pre 中的实验标识")
    ap.add_argument("--time-scale", type=float, help="复核 --pre 编程题评分标识时采用的判分时限系数")
    source.add_argument("--calibration", help="使用校准选中的预跑成绩")
    ap.add_argument("--sims", type=int, default=1000)
    a = ap.parse_args(); rng = random.Random(20261103)
    if a.sims <= 0:
        ap.error("--sims 必须为正整数")
    if a.pre or a.calibration:
        if a.calibration:
            import os
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import provenance, suites
            with open(a.calibration, encoding="utf-8") as f:
                calibration = json.load(f)
            if not isinstance(calibration, dict):
                ap.error("校准文件格式无效")
            quality = calibration.get("quality")
            final = calibration.get("final")
            if (type(calibration.get("schema_version")) is not int or calibration.get("schema_version") != 2
                    or not isinstance(quality, dict)
                    or not isinstance(final, list) or not final
                    or quality.get("verified") is not True
                    or quality.get("pilot_issues") != []
                    or not isinstance(quality.get("arm"), str) or not quality["arm"]
                    or type(quality.get("repeats")) is not int or quality["repeats"] < 1
                    or not calibration.get("experiment")
                    or quality.get("experiment") != calibration.get("experiment")):
                ap.error("校准文件缺少有效的预跑质量核验记录（可能是旧版或未通过质量门的文件），请重新运行 calibrate.py 或改用 --pre")
            raw_passes = calibration.get("pilot_passes")
            if not isinstance(raw_passes, dict):
                ap.error("校准文件缺少 pilot_passes")
            want_digest = provenance.digest([
                quality["experiment"], quality["arm"], quality["repeats"], final,
                sorted((tid, passes) for tid, passes in raw_passes.items()),
            ])
            if quality.get("pilot_digest") != want_digest:
                ap.error("校准文件的预跑成绩摘要与质量记录不一致，请重新运行 calibrate.py 或改用 --pre")
            chosen = {x["task_id"] if isinstance(x, dict) else x for x in final}
            if chosen & suites.DIAGNOSTIC_ONLY:
                ap.error("校准文件含仅供诊断的题，请用当前题库重新校准")
            d = {tid: v for tid, v in raw_passes.items() if tid in chosen and v}
            if chosen - set(d):
                ap.error("正式题单含未预跑题，不能按残缺题单估计功效")
        else:
            import os
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import analyze, outcomes
            # 审计 S-16：与报告同一口径过滤（自检拦下 / 判分器报错 / 未判分不算），同一道题只用最新指纹
            accepted = analyze.report_scope(tasks_dir=os.path.abspath(a.suite_dir)).accepted_shas if a.suite_dir else None
            with outcomes.grading_scale(a.time_scale):
                d = {tid: passes for tid, (_, passes) in analyze.pre_pass_rates(
                    a.pre, arm=a.arm, experiment=a.experiment, accepted_shas=accepted).items() if passes}
        if not d:
            ap.error("没有可用于功效估计的预跑成绩")
        if any(not isinstance(v, list) or not v or any(not isinstance(p, bool) for p in v) for v in d.values()):
            ap.error("预跑成绩必须是非空布尔列表")
        base = [jeffreys(sum(v), len(v)) for v in d.values()]  # S-01：不把观测 p̂ 当真值
        why = power_skip_reason(len(base), min(len(v) for v in d.values()))
        if why:
            print(f"! 不估计功效：{why}。请在 calibrate 之后用完整题单、每题至少 {MIN_POWER_REPS} 遍预跑重算。")
            sys.exit(0)
        print(f"! {APPROX_NOTE}。")
    else:
        import suites
        base = prior(suites.DEFAULT_CORE_SIZE, rng)
    print(f"题数 {len(base)}，平均答对率 {statistics.fmean(base):.2f}")
    print("margin(分)  r=1    r=2    r=3    r=5    （真实 Δ=0 时证明非劣效的把握）")
    for m in (2, 3, 5, 8):
        row = [power(base, r, m / 100, a.sims) for r in (1, 2, 3, 5)]
        print(f"   {m:>2}      " + "  ".join(f"{x:.2f}" for x in row))
    def effective_delta(delta):
        # 候选成功率被截断在 [0,1] 后，实际降幅不再等于名义目标；报告必须写实际值。
        return statistics.fmean(min(1.0, max(0.0, p + delta)) - p for p in base)

    eff5 = effective_delta(-.05)
    if abs(eff5 + .05) < 1e-12:
        print("\n若真实恰好掉 5 分（Δ=−5，正好在界限上），r=3 时被误判为“非劣效”的概率（应≈2.5%）：",
              power(base, 3, .05, a.sims, delta=-.05))
    else:
        print(f"\n若名义目标掉 5 分（Δ=−5），因候选成功率下限截断为 0，实际平均仅掉 {abs(eff5)*100:.4g} 分"
              f"（Δ={eff5*100:.4g}pp，不是 −5pp，真实差异已在边界内），r=3 时能证明非劣效的把握（功效；不是误判率）：",
              power(base, 3, .05, a.sims, delta=-.05))
    eff3 = effective_delta(-.03)
    if abs(eff3 + .03) < 1e-12:
        print("若真实掉 3 分（Δ=−3），r=3、margin 5 时能证明非劣效的把握：", power(base, 3, .05, a.sims, delta=-.03))
    else:
        print(f"若名义目标掉 3 分（Δ=−3），因候选成功率下限截断为 0，实际平均仅掉 {abs(eff3)*100:.4g} 分"
              f"（Δ={eff3*100:.4g}pp），r=3、margin 5 时能证明非劣效的把握：",
              power(base, 3, .05, a.sims, delta=-.03))
