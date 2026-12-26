"""Four new agent_v4 file-based challenges (three two-turn handoff tasks + one multi-doc origin task)."""

from collections import Counter, defaultdict
from itertools import combinations
from . import shards, table


# ---------------------------------------------------------------------------
# 1. pipe-batch-budgetrev (Office, Two-Turn Handoff)
# ---------------------------------------------------------------------------

def budgetrev(rng):
    branches = [f"B{i:02}" for i in range(8)]
    vendors = ["V1", "V2", "V3", "V4"]
    quarters = ["Q1", "Q2"]

    vendor_terms = {}
    vendor_rows = []
    for v in vendors:
        t1_min = rng.randint(18000, 32000)
        t1_bps = rng.randint(250, 500)
        t2_min = t1_min + rng.randint(22000, 40000)
        t2_bps = t1_bps + rng.randint(200, 450)
        cap = rng.randint(3600, 5800)
        if v == "V2":
            cap = max(cap, 4200)
        vendor_terms[v] = (t1_min, t1_bps, t2_min, t2_bps, cap)
        vendor_rows.append([v, t1_min, t1_bps, t2_min, t2_bps, cap])

    orders = []
    for i in range(960):
        oid = f"O{i:04}"
        b = rng.choice(branches)
        q = rng.choice(quarters)
        v = rng.choice(vendors)
        amt = rng.randint(1200, 9800)
        st = "void" if rng.randrange(14) == 0 else "ok"
        orders.append([oid, 1, rng.randint(1, 55), b, q, v, amt, st])
        if rng.random() < 0.36:
            v2 = rng.choice(vendors) if rng.random() < 0.25 else v
            amt2 = max(500, amt + rng.randint(-3000, 2600))
            st2 = "void" if rng.random() < 0.35 else "ok"
            orders.append([oid, 2, rng.randint(56, 100), b, q, v2, amt2, st2])

    # Pick 6 Turn-1 active orders to retroactively void in Turn 2 (stated only in revision_prompt).
    t1_visible = {}
    for row in sorted(orders, key=lambda r: (r[0], r[1])):
        if row[2] <= 60:
            t1_visible[row[0]] = row
    t1_ok_ids = sorted(k for k, r in t1_visible.items() if r[7] == "ok" and r[6] >= 5000)
    extra_voids = sorted(rng.sample(t1_ok_ids, 6))

    def calc_rebates(cutoff, v2_cap_delta=0, forced_voids=()):
        forced = set(forced_voids)
        latest = {}
        for row in sorted(orders, key=lambda r: (r[0], r[1])):
            if row[2] <= cutoff:
                latest[row[0]] = row
        gross = Counter()
        for oid, _, _, b, q, v, amt, st in latest.values():
            if st == "ok" and oid not in forced:
                gross[b, q, v] += amt
        out = {}
        for b in branches:
            qtots = []
            for q in quarters:
                tot = 0
                for v in vendors:
                    t1_min, t1_bps, t2_min, t2_bps, cap = vendor_terms[v]
                    if v == "V2":
                        cap = max(0, cap + v2_cap_delta)
                    g = gross[b, q, v]
                    b1 = max(0, min(g, t2_min) - t1_min)
                    b2 = max(0, g - t2_min)
                    raw = (b1 * t1_bps + b2 * t2_bps + 5000) // 10000
                    tot += min(cap, raw)
                qtots.append(tot)
            out[b] = qtots
        return out

    reb1 = calc_rebates(60)
    reb2 = calc_rebates(100, v2_cap_delta=-1500, forced_voids=extra_voids)

    base_budgets = {}
    projects = []
    by_branch = defaultdict(list)
    pid_idx = 0
    for b in branches:
        # Ensure base budget + min(reb1, reb2) comfortably supports multiple projects and locked carryover.
        base = rng.randint(16000, 24000)
        base_budgets[b] = base
        for j in range(10):
            pid = f"P{pid_idx:03}"
            pid_idx += 1
            cost = rng.randint(3600, 8800)
            slots = rng.randint(1, 3)
            benefit = rng.randint(18, 65) + (cost // 400)
            grp = rng.choice(["-", "-", "-", "g1", "g2"])
            lock = 1 if j in (0, 1) else 0
            rec = (pid, b, cost, slots, benefit, grp, lock)
            projects.append(list(rec))
            by_branch[b].append(rec)

    def solve_alloc(budgets, max_slots, prev_funded=None):
        prev_set = set(prev_funded or ())
        # Per-branch optimal subset for each slot count.
        branch_opts = []
        for b in branches:
            items = by_branch[b]
            cap_b = budgets[b]
            best_by_s = {}
            n = len(items)
            for mask in range(1 << n):
                spent = 0
                slots = 0
                benefit = 0
                groups = set()
                ok = True
                chosen = []
                for i in range(n):
                    pid, _, cost, sl, ben, grp, lock = items[i]
                    picked = bool(mask & (1 << i))
                    if picked:
                        if grp != "-" and grp in groups:
                            ok = False
                            break
                        if grp != "-":
                            groups.add(grp)
                        spent += cost
                        slots += sl
                        benefit += ben
                        chosen.append(pid)
                    else:
                        if pid in prev_set:
                            if lock:
                                ok = False
                                break
                            spent += cost // 4
                            benefit -= 5
                if not ok or spent > cap_b or slots > max_slots:
                    continue
                score = (-benefit, spent, slots, len(chosen), chosen)
                prev_best = best_by_s.get(slots)
                if prev_best is None or score < prev_best:
                    best_by_s[slots] = score
            assert best_by_s, f"infeasible branch {b}"
            branch_opts.append(best_by_s)

        dp = {0: (0, 0, 0, 0, [])}
        for opts in branch_opts:
            nxt = {}
            for s0, (nb0, sp0, sl0, cnt0, ids0) in dp.items():
                for s1, (nb1, sp1, sl1, cnt1, ids1) in opts.items():
                    s = s0 + s1
                    if s > max_slots:
                        continue
                    cand = (nb0 + nb1, sp0 + sp1, sl0 + sl1, cnt0 + cnt1, ids0 + ids1)
                    old = nxt.get(s)
                    if old is None or cand < old:
                        nxt[s] = cand
            dp = nxt
        best = min(dp.values())
        return best[4], [-best[0], best[1], best[2]]

    bud1 = {b: base_budgets[b] + sum(reb1[b]) for b in branches}
    funded1, totals1 = solve_alloc(bud1, max_slots=30)
    bud2 = {b: base_budgets[b] + sum(reb2[b]) for b in branches}
    funded2, totals2 = solve_alloc(bud2, max_slots=26, prev_funded=funded1)

    set1, set2 = set(funded1), set(funded2)
    kept = sorted(set1 & set2)
    cancelled = sorted(set1 - set2)
    added = sorted(set2 - set1)
    clawback = {b: [reb2[b][0] - reb1[b][0], reb2[b][1] - reb1[b][1]] for b in branches}

    # Sanity check that Turn 2 actually interacts with Turn 1 (nonzero clawback and some change/lock activity).
    assert any(clawback[b] != [0, 0] for b in branches)
    assert kept and (cancelled or added)

    draft_ans = {
        "rebates": reb1,
        "budgets": bud1,
        "funded": funded1,
        "totals": totals1,
    }
    rev_ans = {
        "rebates": reb2,
        "clawback": clawback,
        "budgets": bud2,
        "funded": funded2,
        "kept": kept,
        "cancelled": cancelled,
        "added": added,
        "totals": totals2,
    }

    ws = shards(rng, "orders", "order_id rev logged branch quarter vendor amount_cents status", orders + orders[::17], 11)
    ws["vendors.csv"] = table("vendor tier1_min tier1_bps tier2_min tier2_bps cap_cents", vendor_rows)
    ws["budgets.csv"] = table("branch base_budget", [[b, base_budgets[b]] for b in branches])
    ws["projects.csv"] = table("project_id branch cost_cents slots benefit group priority_lock", projects)
    ws["manual/settlement.md"] = """# 采购返利月结口径
orders 目录下各分片汇总同一批采购流水，完全相同的行可能重复导出，只计一次。
给定截止日 cutoff：仅保留 logged <= cutoff 的记录，按 order_id 取最大 rev，再剔除 status 为 void 的订单。修订版本可能修改供应商、金额或状态，均以所选版本为准。
按 (branch, quarter, vendor) 汇总有效订单的 amount_cents 得总额 G。返利采用超额累进分段计算，全部用整数分：
- 不超过 tier1_min 的部分返利为 0；
- 位于 (tier1_min, tier2_min] 的部分按 tier1_bps / 10000 计；
- 超过 tier2_min 的部分按 tier2_bps / 10000 计。
将两段分子相加后除以 10000，按精确四舍五入（恰好半向上，即 (分子 + 5000) // 10000）取整分，再以该供应商的 cap_cents 为上限（按每店、每季、每供应商独立封顶）。
各分公司本轮可用净预算 = budgets.csv 中的 base_budget + Q1 返利合计 + Q2 返利合计。
"""
    ws["manual/allocation.md"] = """# 项目立项优化规则
projects.csv 列出 8 家分公司的候选项目。每个项目只能全选或不选。
约束：
1. 每家分公司所选项目的支出总额不得超过本公司可用净预算；
2. 同一分公司内，group 非短横线（-）且同名的项目最多选一个；
3. 全公司所有入选项目的 slots 之和不得超过本轮全局工位上限 max_slots。
优化目标依次为：
1. 全公司净收益（入选项目 benefit 之和减去惩罚项，初稿无惩罚）最大；
2. 全公司总支出（入选项目 cost_cents 之和加上取消费，初稿无取消费）最小；
3. 全公司总占用工位（slots 之和）最小；
4. 入选项目总数最少；
5. 按 project_id 字典升序排列的入选列表字典序最小。
"""

    prompt = (
        "按 manual/settlement.md 和 manual/allocation.md，以截止日 cutoff=60、全局工位上限 max_slots=30 完成初稿核算与立项优化。"
        "交付 draft.json，顶层仅含四个字段：rebates（分公司到 [Q1返利,Q2返利] 整数列表的映射）、budgets（分公司到可用净预算整数的映射）、"
        "funded（按字典升序排列的入选 project_id 字符串列表）、totals（[净收益,总支出,总工位] 三个整数）。"
        "所有数值均使用 JSON 整数，CSV 为带 BOM 的 UTF-8 且行序不定。"
    )
    revision_prompt = (
        f"现在收到审计修订通知，请**不要修改或删除已交付的 draft.json**，并基于以下变更重新计算并交付 result.json：\n"
        f"1. 采购流水截止日提升至 cutoff=100；此外，以下 6 笔订单经审计追溯作废（无论其 rev<=100 状态如何一律按 void 剔除）：{', '.join(extra_voids)}。\n"
        f"2. 供应商 V2 的单季单店封顶 cap_cents 下调 1500 分（最低为 0），其余供应商条款不变。\n"
        f"3. 全局工位上限下调至 max_slots=26。\n"
        f"4. 与初稿 draft.json 的衔接约束：凡是在 draft.json 的 funded 中已经入选的项目，若其 priority_lock=1 则已不可撤销，本轮必须继续入选；"
        f"若其 priority_lock=0 且本轮被取消（不再入选），该项目所属分公司必须从本轮可用净预算中扣除取消费 cost_cents // 4（向下取整，同时计入全公司总支出），"
        f"并且全公司净收益减少 5 分（每取消一个扣 5）。未在 draft.json 中入选的项目本轮可以自由新选或继续不选，无额外费用。\n"
        f"交付 result.json，顶层仅含八个字段：rebates（修订后分公司到 [Q1,Q2] 映射）、clawback（分公司到 [Q1差额,Q2差额] 映射，即修订后减初稿的有符号整数）、"
        f"budgets（修订后净预算映射）、funded（修订后入选 project_id 升序列表）、kept（初稿与本轮均入选的升序列表）、"
        f"cancelled（初稿入选但本轮取消的升序列表）、added（本轮新入选的升序列表）、totals（[扣除惩罚后的净收益,含取消费的总支出,总工位] 三个整数）。"
        f"再次确认：严禁改动 draft.json。"
    )
    return prompt, revision_prompt, ws, {"draft": draft_ans, "revision": rev_ans}


# ---------------------------------------------------------------------------
# 2. know-case-statute (Knowledge, Two-Turn Handoff — 3-Valued Grounded Defeasible)
# ---------------------------------------------------------------------------

def statute(rng):
    base_pool = ["pub", "cross", "small", "urgent", "legacy", "bonded"]
    derived_pool = ["exempt", "restricted", "fasttrack", "audit", "flagged", "approve", "deny"]
    opposites = {
        "approve": "deny", "deny": "approve",
        "exempt": "restricted", "restricted": "exempt",
        "fasttrack": "audit", "audit": "fasttrack",
    }
    tier_rank = {"statute": 3, "regulation": 2, "bulletin": 1}
    tiers = ["statute", "regulation", "bulletin"]
    areas = ["*", "N", "S", "NA", "NB", "SA", "SB"]
    cats = ["*", "fin", "med", "data"]

    rules = []
    # Random rule set R000..R084 (avoid simultaneous "*" area & "*" category so dedicated planted cases stay clean)
    for i in range(85):
        rid = f"R{i:03}"
        tier = rng.choice(["bulletin"] * 4 + ["regulation"] * 3 + ["statute"] * 2)
        area = rng.choice(areas)
        cat = rng.choice(cats[1:] if area == "*" else cats)
        eff_s = rng.randint(0, 35)
        eff_e = eff_s + rng.randint(35, 85)
        pub = rng.randint(0, 65)
        # Keep intermediate derivations feeding into approve/deny cleanly
        concl = rng.choice(derived_pool)
        pos = []
        neg = []
        if concl in ("approve", "deny"):
            pos.append(rng.choice(base_pool + ["exempt", "restricted", "fasttrack", "audit", "flagged"]))
            if rng.random() < 0.45:
                neg.append(rng.choice(["restricted", "flagged", "audit", "exempt"]))
        else:
            pos.append(rng.choice(base_pool))
            if rng.random() < 0.35:
                neg.append(rng.choice(base_pool + ["flagged", "restricted"]))
        neg = [p for p in neg if p not in pos and p != concl]
        pos = [p for p in pos if p != concl]
        rules.append([rid, tier, area, cat, eff_s, eff_e, pub, "|".join(pos) or "-", "|".join(neg) or "-", concl])

    # Explicit overrides among random rules
    overrides = []
    seq = 1
    for _ in range(70):
        a, b = rng.sample([r[0] for r in rules], 2)
        overrides.append([seq, a, b, rng.randint(0, 80), rng.randint(0, 60), rng.choice(["defeat", "defeat", "revoke_defeat"])])
        seq += 1

    # Planted rules on dedicated jurisdiction "EA" & category "port" so random rules never interfere.
    assert all(r[7] != "-" for r in rules)

    planted_rules = [
        # P1: 3-hop reinstatement (R901 defeats R902, R902 defeats R903 -> R903 reinstated -> approve!)
        ["R901", "bulletin", "E1", "port", 0, 100, 10, "p_rein", "-", "exempt"],
        ["R902", "bulletin", "E1", "port", 0, 100, 12, "p_rein", "-", "flagged"],
        ["R903", "bulletin", "E1", "port", 0, 100, 15, "p_rein", "-", "approve"],
        # P2: 2-cycle mutual attack (same tier, area, cat -> undecided -> escalate in T1; resolved by published in T2!)
        ["R904", "regulation", "E2", "port", 0, 100, 10, "p_cyc2", "-", "approve"],
        ["R905", "regulation", "E2", "port", 0, 100, 20, "p_cyc2", "-", "deny"],
        # P3: 3-cycle via explicit defeats (R906 -> R907 -> R908 -> R906 -> all undecided -> escalate!)
        ["R906", "bulletin", "E3", "port", 0, 100, 10, "p_cyc3", "-", "approve"],
        ["R907", "bulletin", "E3", "port", 0, 100, 11, "p_cyc3", "-", "audit"],
        ["R908", "bulletin", "E3", "port", 0, 100, 12, "p_cyc3", "-", "flagged"],
        # P4: undecided precondition overridden by accepted attacker -> rule rejected (NOT undecided!), so approve stands!
        ["R909", "bulletin", "E4", "port", 0, 100, 10, "p_ovrd", "-", "exempt"],
        ["R910", "bulletin", "E4", "port", 0, 100, 10, "p_ovrd", "-", "restricted"],  # mutual with R909 -> both undecided!
        ["R911", "bulletin", "E4", "port", 0, 100, 15, "exempt", "-", "deny"],         # has undecided pos_req, BUT attacked by R912!
        ["R912", "statute",  "E4", "port", 0, 100, 16, "p_ovrd", "-", "approve"],      # statute beats bulletin -> R911 rejected -> approve!
        # P5: Grandfathering APPLIED (T1: R913->exempt->R913b->approve, blocking R914; T2: R913 revoked -> exempt=F -> R914 regulation denies -> grandfathered!)
        ["R913",  "bulletin",   "E5", "port", 0, 100, 10, "p_gf_ok", "-",      "exempt"],
        ["R913b", "regulation", "E5", "port", 0, 100, 10, "exempt",  "-",      "approve"],
        ["R914",  "regulation", "E5", "port", 0, 100, 10, "p_gf_ok", "exempt", "deny"],
        # P6: Grandfathering BLOCKED by statute deny in T2 (T1 approves via R915; T2 adds statute R999 concluding deny on p_gf_blk!)
        ["R915", "bulletin", "E6", "port", 0, 100, 10, "p_gf_blk", "-", "approve"],
    ]
    rules.extend(planted_rules)
    overrides.extend([
        [seq,     "R901", "R902", 5, 0, "defeat"],
        [seq + 1, "R902", "R903", 5, 0, "defeat"],
        [seq + 2, "R906", "R907", 5, 0, "defeat"],
        [seq + 3, "R907", "R908", 5, 0, "defeat"],
        [seq + 4, "R908", "R906", 5, 0, "defeat"],
    ])
    seq += 5

    # Pick 1 additional random bulletin to revoke in Turn 2 alongside R913.
    revoked_extra = sorted(r[0] for r in rules if r[1] == "bulletin" and not r[0].startswith("R9"))[:2]
    revoked_v2 = ["R913", revoked_extra[0]]
    new_statute_v2 = ["R999", "statute", "*", "*", 30, 100, 50, "p_gf_blk", "-", "deny"]

    cases = []
    for i in range(110):
        cid = f"C{i:03}"
        area = rng.choice(["NA", "NB", "SA", "SB"])
        cat = rng.choice(["fin", "med", "data"])
        day = rng.randint(10, 88)
        asof = rng.randint(25, 95)
        facts = sorted(rng.sample(base_pool, rng.randint(1, 3)))
        cases.append([cid, area, cat, day, asof, "|".join(facts)])
    # Planted boundary cases
    cases.extend([
        ["C901", "E1", "port", 40, 60, "p_rein"],
        ["C902", "E2", "port", 45, 65, "p_cyc2"],
        ["C903", "E3", "port", 45, 65, "p_cyc3"],
        ["C904", "E4", "port", 45, 65, "p_ovrd"],
        ["C905", "E5", "port", 45, 65, "p_gf_ok"],
        ["C906", "E6", "port", 45, 65, "p_gf_blk"],
    ])

    def evaluate_case(case_row, *, version2=False):
        cid, area, cat, day, asof, fstr = case_row
        base_facts = set(fstr.split("|")) if fstr and fstr != "-" else set()
        amend_active = version2 and asof >= 50 and day >= 30
        all_rules = list(rules) + ([new_statute_v2] if amend_active else [])
        revoked = set(revoked_v2) if amend_active else set()

        app = {}
        for r in all_rules:
            rid, tier, r_area, r_cat, es, ee, pub, pos_s, neg_s, concl = r
            if rid in revoked:
                continue
            if r_area != "*" and not area.startswith(r_area):
                continue
            if r_cat != "*" and r_cat != cat:
                continue
            if not (es <= day < ee) or pub > asof:
                continue
            pos = [] if pos_s == "-" else pos_s.split("|")
            neg = [] if neg_s == "-" else neg_s.split("|")
            app[rid] = (tier_rank[tier], 0 if r_area == "*" else len(r_area), int(r_cat != "*"), pub, pos, neg, concl, tier)

        # Build explicit defeat edges (only between applicable rules)
        latest_ov = {}
        for oseq, a, b, posted, since, mode in overrides:
            if posted <= asof and since <= day:
                key = (a, b)
                if key not in latest_ov or (posted, oseq) > latest_ov[key][0]:
                    latest_ov[key] = ((posted, oseq), mode)
        attackers = {rid: set() for rid in app}
        for (a, b), (_, mode) in latest_ov.items():
            if mode == "defeat" and a in app and b in app:
                attackers[b].add(a)

        # Opposing conclusion attacks
        rids = sorted(app)
        for i, a in enumerate(rids):
            ta, da, ca, pa, _, _, con_a, _ = app[a]
            opp = opposites.get(con_a)
            if not opp:
                continue
            for b in rids[i + 1:]:
                tb, db, cb, pb, _, _, con_b, _ = app[b]
                if con_b != opp:
                    continue
                ka = (ta, da, ca, pa) if amend_active else (ta, da, ca)
                kb = (tb, db, cb, pb) if amend_active else (tb, db, cb)
                if ka > kb:
                    attackers[b].add(a)
                elif kb > ka:
                    attackers[a].add(b)
                else:
                    attackers[a].add(b)
                    attackers[b].add(a)

        # 3-valued Grounded Fixed Point (T / F / U)
        r_state = {rid: "U" for rid in app}
        all_preds = set(derived_pool)
        for r in app.values():
            all_preds.update(r[4])
            all_preds.update(r[5])
            all_preds.add(r[6])
        p_state = {}
        for p in all_preds:
            if p in derived_pool:
                p_state[p] = "U"
            else:
                p_state[p] = "T" if p in base_facts else "F"

        by_concl = defaultdict(list)
        for rid, info in app.items():
            by_concl[info[6]].append(rid)

        changed = True
        while changed:
            changed = False
            for rid, info in app.items():
                if r_state[rid] != "U":
                    continue
                pos, neg = info[4], info[5]
                if (
                    any(p_state[p] == "F" for p in pos)
                    or any(p_state[p] == "T" for p in neg)
                    or any(r_state[a] == "T" for a in attackers[rid])
                ):
                    r_state[rid] = "F"
                    changed = True
                elif (
                    all(p_state[p] == "T" for p in pos)
                    and all(p_state[p] == "F" for p in neg)
                    and all(r_state[a] == "F" for a in attackers[rid])
                ):
                    r_state[rid] = "T"
                    changed = True
            for p in derived_pool:
                if p_state[p] != "U":
                    continue
                rs = by_concl[p]
                if any(r_state[r] == "T" for r in rs):
                    p_state[p] = "T"
                    changed = True
                elif all(r_state[r] == "F" for r in rs):
                    p_state[p] = "F"
                    changed = True

        ap, dn = p_state["approve"], p_state["deny"]
        if dn == "T":
            verdict = "deny"
        elif ap == "T" and dn == "F":
            verdict = "approve"
        elif ap == "U" or dn == "U":
            verdict = "escalate"
        else:
            verdict = "defer"
        acc_concls = sorted(p for p in derived_pool if p_state[p] == "T")
        undec_rules = sorted(r for r, st in r_state.items() if st == "U")
        statute_deny = any(r_state[r] == "T" and app[r][7] == "statute" for r in by_concl["deny"])
        return verdict, acc_concls, undec_rules, statute_deny

    draft_cases = {}
    for c in cases:
        v, acc, und, _ = evaluate_case(c, version2=False)
        draft_cases[c[0]] = [v, acc, und]

    # Verify planted Turn-1 behaviors!
    assert draft_cases["C901"][0] == "approve"
    assert draft_cases["C902"][0] == "escalate" and draft_cases["C902"][2] == ["R904", "R905"]
    assert draft_cases["C903"][0] == "escalate" and draft_cases["C903"][2] == ["R906", "R907", "R908"]
    assert draft_cases["C904"][0] == "approve" and "R911" not in draft_cases["C904"][2]
    assert draft_cases["C905"][0] == "approve"
    assert draft_cases["C906"][0] == "approve"

    rev_verdicts = {}
    grandfathered = []
    flipped = []
    for c in cases:
        cid, _, _, day, _, _ = c
        raw_v2, _, und2, stat_deny = evaluate_case(c, version2=True)
        v1 = draft_cases[cid][0]
        final_v2 = raw_v2
        if v1 == "approve" and day < 60:
            if raw_v2 in ("defer", "escalate") or (raw_v2 == "deny" and not stat_deny):
                final_v2 = "grandfathered"
                grandfathered.append(cid)
        rev_verdicts[cid] = [raw_v2, final_v2, und2]
        if final_v2 != v1:
            flipped.append(cid)

    # Verify planted Turn-2 behaviors!
    assert rev_verdicts["C902"][0] == "deny" and rev_verdicts["C902"][2] == []
    assert rev_verdicts["C905"][0] == "deny" and rev_verdicts["C905"][1] == "grandfathered"
    assert rev_verdicts["C906"][0] == "deny" and rev_verdicts["C906"][1] == "deny"

    ws = shards(rng, "rules", "rule_id tier jurisdiction category eff_start eff_end published pos_reqs neg_reqs conclusion", rules, 6)
    ws.update(shards(rng, "overrides", "seq attacker_rule target_rule posted since mode", overrides, 5))
    ws["cases.csv"] = table("case_id jurisdiction category day asof base_facts", cases)
    ws["manual/01_applicability.md"] = """# 规范适用范围与攻击关系
本手册规定封闭世界合规推理规则。所有规则在 rules 分片中，显式废止记录在 overrides 分片中，待审案件在 cases.csv 中。
1. **规则适用条件**：对某案件 (jurisdiction, category, day, asof)，一条规则适用当且仅当：
   - 辖区匹配：规则 jurisdiction 为 `*`，或案件 jurisdiction 以规则 jurisdiction 为前缀；
   - 类别匹配：规则 category 为 `*`，或与案件 category 相同；
   - 有效期与发布日：eff_start <= day < eff_end 且 published <= asof。
2. **显式废止（overrides）**：仅筛选 posted <= asof 且 since <= day 的记录；对每一对 (attacker_rule, target_rule)，取 (posted, seq) 最大的最后一条。若其 mode 为 `defeat` 且双方均适用本案，则建立有向攻击 `attacker_rule -> target_rule`；若为 `revoke_defeat` 或任一方不适用，则不建攻击。
3. **冲突自动攻击**：对立结论对共三组：`approve <-> deny`、`exempt <-> restricted`、`fasttrack <-> audit`。若两条适用本案的规则导出互为对立的结论，比较其优先级元组 `(tier层级, 辖区具体度, 类别是否精确)`：
   - tier 层级：`statute`=3 > `regulation`=2 > `bulletin`=1；
   - 辖区具体度：`*` 记 0，其余记辖区代码字符长度（如 `N` 记 1，`NA` 记 2）；
   - 类别精确度：非 `*` 记 1，`*` 记 0。
   若一方元组严格大于另一方，则高优先级向低优先级建**单向攻击**；若完全相等，则双方建立**双向互攻**。
"""
    ws["manual/02_defeasible.md"] = """# 三值可废止基础不动点语义
推导谓词固定为 7 个：`exempt`、`restricted`、`fasttrack`、`audit`、`flagged`、`approve`、`deny`。其余出现在规则前提中的符号均为基础事实。
对每个案件独立计算：
- 基础事实：出现在本案 base_facts（竖线分隔）中的恒为真（T），其余基础事实恒为假（F）。
- 初始时，所有适用本案的规则状态为未知（U），全部 7 个推导谓词状态为未知（U）。
- 重复执行以下单调更新，直至不再有任何状态变化：
  1. 对每条仍为 U 的适用规则 r（pos_reqs 为需为真的前提，neg_reqs 为需为假的前提，短横线表示空集）：
     - 若任一 pos_reqs 为 F，**或**任一 neg_reqs 为 T，**或**存在至少一条攻击 r 的适用规则为**采纳（T）**，则 r 转为**否决（F）**；
     - 若全部 pos_reqs 为 T，**且**全部 neg_reqs 为 F，**且**全部攻击 r 的适用规则均为**否决（F）**（无攻击者也满足），则 r 转为**采纳（T）**。
  2. 对每个仍为 U 的推导谓词 p：
     - 若存在至少一条结论为 p 的适用规则为 T，则 p 转为 T；
     - 若全部结论为 p 的适用规则均为 F（包括没有任何适用规则以 p 为结论），则 p 转为 F。
- 不动点收敛后，仍处于 U 的规则和谓词保持**未决（U）**。注意：被采纳规则击败的攻击者会转为 F，从而可使其目标重新被采纳（恢复效应）；未决前提若同时遇到已采纳攻击者，规则仍应转为 F 而非留在 U。
"""
    ws["manual/03_verdict.md"] = """# 最终裁定口径
根据不动点收敛后 `approve` 与 `deny` 两个推导谓词的三值状态确定案件裁定：
- 若 `deny` 为 T，裁定为 `"deny"`；
- 否则若 `approve` 为 T 且 `deny` 为 F，裁定为 `"approve"`；
- 否则若 `approve` 为 U 或 `deny` 为 U，裁定为 `"escalate"`；
- 否则（两者均为 F），裁定为 `"defer"`。
"""

    prompt = (
        "按 manual 下的三份说明对 cases.csv 中全部案件进行初稿合规推理。"
        "交付 draft.json，顶层仅含一个字段 cases，为 case_id 到 [裁定字符串, 全部为真(T)的推导谓词字典升序列表, 全部未决(U)的适用规则id字典升序列表] 的映射。"
        "CSV 为带 BOM 的 UTF-8 且行序不定。"
    )
    revision_prompt = (
        f"现在发布紧急解释令与祖父条款，请**不要修改或删除已交付的 draft.json**，重新计算并交付 result.json：\n"
        f"1. 紧急解释令仅对满足 `asof >= 50` 且 `day >= 30` 的案件生效（其余案件规则集与排序规则不变）：\n"
        f"   - 废止公告规则 {', '.join(revoked_v2)}（视为不适用）；\n"
        f"   - 新增一条适用全国全类别的 statute 规则：rule_id=`R999`, tier=`statute`, jurisdiction=`*`, category=`*`, eff_start=30, eff_end=100, published=50, pos_reqs=`p_gf_blk`, neg_reqs=`-`, conclusion=`deny`；\n"
        f"   - 同级冲突自动攻击新增第四排序键 `published`（发布日更大者严格击败发布日更小者，仅当四项全等时才互攻）。\n"
        f"2. 先按修订后规则算出每个案件的新版原始裁定 `raw_v2` 和未决适用规则列表 `undecided_v2`。\n"
        f"3. **祖父条款（衔接 draft.json）**：凡是在 draft.json 中裁定为 `\"approve\"` 且本案 `day < 60` 的案件：\n"
        f"   - 若其 `raw_v2` 为 `\"defer\"` 或 `\"escalate\"`，最终裁定改为 `\"grandfathered\"`；\n"
        f"   - 若其 `raw_v2` 为 `\"deny\"`，仅当本案修订后不动点中**至少有一条 tier 为 `statute` 且结论为 `deny` 的规则为 T** 时保持 `\"deny\"`，否则最终裁定改为 `\"grandfathered\"`；\n"
        f"   - 其余情况最终裁定等于 `raw_v2`。\n"
        f"交付 result.json，顶层仅含三个字段：verdicts（case_id 到 [raw_v2, final_v2, undecided_v2升序列表] 的映射）、"
        f"grandfathered（最终裁定为 grandfathered 的 case_id 字典升序列表）、flipped（final_v2 与 draft.json 中裁定不同的 case_id 字典升序列表）。"
        f"再次确认：严禁改动 draft.json。"
    )
    return prompt, revision_prompt, ws, {
        "draft": {"cases": draft_cases},
        "revision": {"verdicts": rev_verdicts, "grandfathered": sorted(grandfathered), "flipped": sorted(flipped)},
    }


# ---------------------------------------------------------------------------
# 3. know-case-origin (Knowledge, Single-Turn Multi-Doc FTA Rules of Origin + TRQ)
# ---------------------------------------------------------------------------

def origin(rng):
    treaties = [
        ("T1", {"A", "B", "C"}, "diagonal", 1, 1000),
        ("T2", {"A", "B", "D"}, "full",     1,  800),
        ("T3", {"A", "E"},      "diagonal", 0, 1000),
    ]
    treaty_map = {t[0]: t for t in treaties}
    minimal_ops = {"repack", "label", "sort", "dilute", "simple_mix"}
    substantive_ops = ["forge", "weave", "assemble", "refine", "mold", "solder"]
    excluded_chapters = {"50", "61"}

    # PSR per (treaty, hs4) plus wildcard fallback
    hs_chapters = ["28", "39", "50", "61", "73", "84", "85"]
    psr = {}
    psr_rows = []
    for tname, *_ in treaties:
        # Wildcard fallback
        psr[tname, "*"] = ("RVC_BD", "-", 4500)
        psr_rows.append([tname, "*", "RVC_BD", "-", 4500])
    special_psrs = [
        ("T1", "8401", "CTC",            "CTH",  0),
        ("T1", "5001", "CTC",            "CTH",  0),
        ("T1", "8501", "RVC_BU",         "-",    5000),
        ("T1", "7301", "CTC_AND_RVC_BD", "CTSH", 4500),
        ("T1", "3901", "CTC_OR_RVC_BU",  "CTH",  4000),
        ("T2", "8401", "RVC_BU",         "-",    5000),
        ("T2", "8501", "RVC_BU",         "-",    5500),
        ("T2", "5001", "CTC",            "CTH",  0),
        ("T2", "7301", "CTC_AND_RVC_BD", "CTH",  4500),
        ("T2", "3901", "RVC_BD",         "-",    4000),
        ("T3", "8401", "CTC",            "CTH",  0),
        ("T3", "8501", "RVC_BU",         "-",    5000),
        ("T3", "5001", "CTC",            "CTH",  0),
        ("T3", "7301", "CTC_AND_RVC_BD", "CTH",  4500),
        ("T3", "3901", "RVC_BU",         "-",    4500),
    ]
    for row in special_psrs:
        psr[row[0], row[1]] = row[2:]
        psr_rows.append(list(row))

    # Build nodes (raw -> sub-assemblies -> final products)
    nodes = {}  # id -> [id, kind, hs, country, exw, wo, ops_str]
    bom = []    # [parent, child, qty]

    def add_node(nid, kind, hs, country, exw, wo, ops_list):
        nodes[nid] = [nid, kind, hs, country, exw, wo, "|".join(ops_list) if ops_list else "-"]

    # --- Planted boundary products (P90..P96) ---
    # Raw materials for planted cases
    add_node("M90", "raw", "840110", "X", 100, 0, [])   # non-orig same heading 8401
    add_node("M91", "raw", "840110", "X", 101, 0, [])   # non-orig 101 (>10% of 1000)
    add_node("M92", "raw", "280110", "A", 400, 1, [])   # orig A
    add_node("M93", "raw", "500110", "X",  50, 0, [])   # non-orig chapter 50 (excluded from de minimis!)
    add_node("M94", "raw", "280210", "B", 300, 1, [])   # orig B
    add_node("M95", "raw", "730210", "X", 300, 0, [])   # non-orig X
    add_node("M96", "raw", "280310", "D", 200, 1, [])   # orig D (partner in T2 only!)
    add_node("M97", "raw", "280410", "E", 400, 1, [])   # orig E (partner in T3 only!)

    # P90: Saved ONLY by De Minimis at exact 10.00% boundary under T1 (8401 CTC CTH; M90 is 100/1000 = 10%)
    add_node("P90", "prod", "840199", "A", 1000, 0, ["forge"])
    bom.extend([["P90", "M90", 1], ["P90", "M92", 1]])
    # P91: Fails De Minimis by 1 cent (101/1000 > 10%) under T1 (CTC)
    add_node("P91", "prod", "840199", "A", 1000, 0, ["forge"])
    bom.extend([["P91", "M91", 1], ["P91", "M92", 1]])
    # P92: Chapter 50 excluded from De Minimis (50/1000 = 5% <= 10%, still FAILS CTC!)
    add_node("P92", "prod", "500199", "A", 1000, 0, ["weave"])
    bom.extend([["P92", "M93", 1], ["P92", "M92", 1]])
    # Sub-assembly SUB93: under T1 (rollup=1, 8501 RVC_BU>=50%): M94(B,300)+local_va(100)=400 vs exw=700 -> 57.1% PASSES!
    # Under T3 (rollup=0): B is not partner, wait let's also make SUB94 in E for T3 rollup=0 vs T1 rollup=1!
    add_node("SUB93", "sub", "850110", "B", 700, 0, ["assemble"])  # M94(300) + M95(300) + local 100 -> VOM=400/700=57.1% in T1 (PASS!)
    bom.extend([["SUB93", "M94", 1], ["SUB93", "M95", 1]])
    # P93: exw=1200, uses SUB93(700) + M95(300) + local_va(200) in A. HS=850199 (RVC_BU>=50% in T1).
    # With rollup=1: SUB93 contributes 700 to VOM -> VOM=900/1200=75% (PASS!). Without rollup: VOM=400+200=600/1200=50%... make local_va=150 (exw=1150): without rollup 550/1150=47.8% FAIL, with rollup 850/1150=73.9% PASS!
    add_node("P93", "prod", "850199", "A", 1150, 0, ["solder"])
    bom.extend([["P93", "SUB93", 1], ["P93", "M95", 1]])
    # SUB94: under T2 (full cumulation, 8501 RVC_BU>=55%): M96(D,200)+M95(X,300)+local_va(50)=exw 550 -> VOM=250/550=45.4% FAILS!
    add_node("SUB94", "sub", "850120", "D", 550, 0, ["assemble"])
    bom.extend([["SUB94", "M96", 1], ["SUB94", "M95", 1]])
    # P94: exw=1000 in A, uses SUB94(550) + local_va(450). HS=850199 (T2 RVC_BU>=55%).
    # Under full cumulation: SUB94 failed, traces through 250 VOM -> P94 VOM = 250 + 450 = 700/1000 = 70% PASS!
    # If treated as diagonal: SUB94 gives 0 VOM -> P94 VOM = 450/1000 = 45% FAIL!
    add_node("P94", "prod", "850199", "A", 1000, 0, ["solder"])
    bom.extend([["P94", "SUB94", 1]])
    # P95: Passes CTC+RVC numerically (7301: local_va=700, M95=300), BUT ops are ONLY minimal ops ["repack", "label"] -> DISQUALIFIED!
    add_node("P95", "prod", "730199", "A", 1000, 0, ["repack", "label"])
    bom.extend([["P95", "M95", 1]])
    # P96: Minimal ops ["repack", "sort"], BUT ALL inputs are originating (M92 in A, 400) -> STILL ORIGINATING!
    add_node("P96", "prod", "730199", "A", 1000, 0, ["repack", "sort"])
    bom.extend([["P96", "M92", 1]])
    # SUB97 & P97: Tests T3 rollup=0! SUB97 in E (8501, RVC_BU>=50%): M97(E,400)+M95(X,300)+local(100)=800 -> VOM=500/800=62.5% PASSES T3!
    # P97 in A (8501, RVC_BU>=50%): uses SUB97(800)+M95(300)+local(50)=1150.
    # Because T3 has rollup=0, SUB97 only passes its VOM=500 (NOT 800!) -> P97 VOM=550/1150=47.8% FAILS T3! (With rollup=1 it would be 850/1150 PASS!)
    add_node("SUB97", "sub", "850130", "E", 800, 0, ["assemble"])
    bom.extend([["SUB97", "M97", 1], ["SUB97", "M95", 1]])
    add_node("P97", "prod", "850199", "A", 1150, 0, ["solder"])
    bom.extend([["P97", "SUB97", 1], ["P97", "M95", 1]])

    # Random raw materials, sub-assemblies, and products
    raw_ids = []
    for i in range(18):
        nid = f"M{i:02}"
        raw_ids.append(nid)
        hs = rng.choice(["2801", "3901", "5001", "7301", "8401", "8501"]) + f"{rng.randint(10, 99)}"
        c = rng.choice(["A", "B", "C", "D", "E", "X", "Y"])
        wo = 0 if c in ("X", "Y") else rng.choice([0, 1, 1, 1])
        add_node(nid, "raw", hs, c, rng.randint(80, 450), wo, [])

    sub_ids = []
    for i in range(10):
        nid = f"SUB{i:02}"
        sub_ids.append(nid)
        hs = rng.choice(["3901", "7301", "8401", "8501"]) + f"{rng.randint(10, 99)}"
        c = rng.choice(["A", "B", "C", "D", "E", "X"])
        kids = rng.sample(raw_ids, rng.randint(2, 3))
        total_k = 0
        for k in kids:
            q = rng.randint(1, 2)
            bom.append([nid, k, q])
            total_k += q * nodes[k][4]
        exw = total_k + rng.randint(60, 450)
        ops = [rng.choice(substantive_ops)] if rng.random() < 0.85 else rng.sample(sorted(minimal_ops), 2)
        add_node(nid, "sub", hs, c, exw, 0, ops)

    prod_ids = ["P90", "P91", "P92", "P93", "P94", "P95", "P96", "P97"]
    for i in range(14):
        nid = f"P{i:02}"
        prod_ids.append(nid)
        hs = rng.choice(["3901", "5001", "7301", "8401", "8501", "2801"]) + f"{rng.randint(10, 99)}"
        c = rng.choice(["A", "B", "C", "D", "E"])
        kids = rng.sample(sub_ids, 1) + rng.sample(raw_ids, rng.randint(1, 2))
        total_k = 0
        for k in kids:
            q = rng.randint(1, 2)
            bom.append([nid, k, q])
            total_k += q * nodes[k][4]
        exw = total_k + rng.randint(100, 700)
        ops = [rng.choice(substantive_ops)] if rng.random() < 0.85 else rng.sample(sorted(minimal_ops), 2)
        add_node(nid, "prod", hs, c, exw, 0, ops)

    children_of = defaultdict(list)
    for par, ch, q in bom:
        children_of[par].append((ch, q))

    def eval_node(nid, tname, memo):
        if nid in memo:
            return memo[nid]
        _, kind, hs, country, exw, wo, ops_s = nodes[nid]
        _, partners, mode, rollup, dm_bps = treaty_map[tname]
        if kind == "raw":
            if country in partners and wo == 1:
                res = (True, exw, 0, [])
            else:
                res = (False, 0, exw, [(hs, exw)])
            memo[nid] = res
            return res
        if country not in partners:
            res = (False, 0, exw, [(hs, exw)])
            memo[nid] = res
            return res
        kids = children_of[nid]
        child_sum = sum(q * nodes[ch][4] for ch, q in kids)
        in_vom = exw - child_sum
        in_vnm = 0
        ctc_inputs = []
        all_orig = True
        for ch, q in kids:
            c_orig, c_vom, c_vnm, c_non = eval_node(ch, tname, memo)
            line_cost = q * nodes[ch][4]
            if c_orig:
                if rollup:
                    in_vom += line_cost
                else:
                    in_vom += q * c_vom
                    in_vnm += q * c_vnm
            else:
                all_orig = False
                if mode == "full":
                    in_vom += q * c_vom
                    in_vnm += q * c_vnm
                    ctc_inputs.extend((chs, q * cc) for chs, cc in c_non)
                else:
                    in_vnm += line_cost
                    ctc_inputs.append((nodes[ch][2], line_cost))
        assert in_vom + in_vnm == exw
        ops = [] if ops_s == "-" else ops_s.split("|")
        if (not all_orig) and ops and all(op in minimal_ops for op in ops):
            orig = False
        else:
            rule_type, ctc_lvl, rvc_bps = psr.get((tname, hs[:4]), psr[tname, "*"])
            def ctc_ok():
                L = {"CC": 2, "CTH": 4, "CTSH": 6}[ctc_lvl]
                failing = sum(cc for chs, cc in ctc_inputs if chs[:L] == hs[:L])
                if failing == 0:
                    return True
                return (hs[:2] not in excluded_chapters) and (failing * 10000 <= exw * dm_bps)
            rvc_bd_ok = (exw - in_vnm) * 10000 >= exw * rvc_bps
            rvc_bu_ok = in_vom * 10000 >= exw * rvc_bps
            if rule_type == "CTC":
                orig = ctc_ok()
            elif rule_type == "RVC_BD":
                orig = rvc_bd_ok
            elif rule_type == "RVC_BU":
                orig = rvc_bu_ok
            elif rule_type == "CTC_AND_RVC_BD":
                orig = ctc_ok() and rvc_bd_ok
            elif rule_type == "CTC_OR_RVC_BU":
                orig = ctc_ok() or rvc_bu_ok
            else:
                raise ValueError(rule_type)
        res = (orig, in_vom, in_vnm, ctc_inputs)
        memo[nid] = res
        return res

    # Verify all planted boundary cases!
    m1, m2, m3 = {}, {}, {}
    assert eval_node("P90", "T1", m1)[0] is True
    assert eval_node("P91", "T1", m1)[0] is False
    assert eval_node("P92", "T1", m1)[0] is False
    assert eval_node("P93", "T1", m1)[0] is True
    assert eval_node("P94", "T2", m2)[0] is True
    assert eval_node("P95", "T1", m1)[0] is False
    assert eval_node("P96", "T1", m1)[0] is True
    assert eval_node("P97", "T3", m3)[0] is False

    # Preferential tariffs per (treaty, hs2)
    tariff_rows = []
    pref_bps = {}
    for tname, *_ in treaties:
        for ch in hs_chapters:
            rate = rng.randint(0, 450)
            pref_bps[tname, ch] = rate
            tariff_rows.append([tname, ch, rate])

    # 22 shipments covering all planted products + random products (plus transshipment test)
    shipments = []
    for idx, pid in enumerate(prod_ids):
        sid = f"S{idx:02}"
        qty = rng.randint(1, 4)
        cval = qty * nodes[pid][4] * 10
        mfn = rng.randint(900, 1800)
        if pid == "P90":
            # Bonded transit through non-party X -> STILL eligible!
            tr, bond = "X", 1
        elif pid == "P96":
            # Unbonded transit through non-party Y -> DISQUALIFIED from all treaties!
            tr, bond = "Y", 0
        else:
            tr = rng.choice(["-", "-", "-", "B", "X", "Y"])
            bond = 0 if tr == "-" else rng.choice([0, 1])
        shipments.append([sid, pid, qty, cval, mfn, tr, bond])

    # Also add a second shipment of P96 WITH bonded transit so P96 is tested both ways!
    shipments.append([f"S{len(shipments):02}", "P96", 2, 2 * nodes["P96"][4] * 10, 1400, "Y", 1])

    eligibility = {}
    for sid, pid, qty, cval, mfn, tr, bond in shipments:
        elig = []
        for tname, partners, *_ in treaties:
            memo = {}
            ok = eval_node(pid, tname, memo)[0]
            if ok and (tr == "-" or tr in partners or bond == 1):
                elig.append(tname)
        eligibility[sid] = elig

    assert "T1" in eligibility["S00"]          # P90 bonded transit -> eligible
    assert eligibility["S06"] == []            # P96 unbonded transit -> disqualified!
    assert "T1" in eligibility[f"S{len(shipments)-1:02}"]  # P96 bonded transit -> eligible!

    # Set binding TRQ caps so global trade-off is forced!
    demand = Counter()
    for sid, _, qty, *_ in shipments:
        for t in eligibility[sid]:
            demand[t] += qty
    trq = {
        "T1": max(4, min(14, int(demand["T1"] * 0.55))),
        "T2": max(4, min(14, int(demand["T2"] * 0.60))),
        "T3": max(4, min(14, int(demand["T3"] * 0.65))),
    }

    # Exact 3D DP over (u1, u2, u3) for optimal TRQ assignment
    q1_max, q2_max, q3_max = trq["T1"], trq["T2"], trq["T3"]
    dp = {(0, 0, 0): (0, 0, [])}
    for sid, pid, qty, cval, mfn, tr, bond in shipments:
        hs2 = nodes[pid][2][:2]
        mfn_duty = (cval * mfn + 5000) // 10000
        opts = [("MFN", mfn_duty, 1, (0, 0, 0))]
        for tname in eligibility[sid]:
            d = (cval * pref_bps[tname, hs2] + 5000) // 10000
            delta = (qty if tname == "T1" else 0, qty if tname == "T2" else 0, qty if tname == "T3" else 0)
            opts.append((tname, d, 0, delta))
        nxt = {}
        for (u1, u2, u3), (tot_d, mfn_c, path) in dp.items():
            for choice, d, is_mfn, (d1, d2, d3) in opts:
                n1, n2, n3 = u1 + d1, u2 + d2, u3 + d3
                if n1 > q1_max or n2 > q2_max or n3 > q3_max:
                    continue
                cand = (tot_d + d, mfn_c + is_mfn, path + [choice])
                key = (n1, n2, n3)
                old = nxt.get(key)
                if old is None or cand < old:
                    nxt[key] = cand
        dp = nxt

    best_key, best_val = min(dp.items(), key=lambda kv: kv[1])
    total_duty, _, chosen_list = best_val
    assignment = {}
    duty = {}
    for (sid, pid, qty, cval, mfn, tr, bond), ch in zip(shipments, chosen_list):
        assignment[sid] = ch
        rate = mfn if ch == "MFN" else pref_bps[ch, nodes[pid][2][:2]]
        duty[sid] = (cval * rate + 5000) // 10000
    assert sum(duty.values()) == total_duty
    quota_used = {"T1": best_key[0], "T2": best_key[1], "T3": best_key[2]}

    ws = {
        "treaties.csv": table("treaty partners mode rollup de_minimis_bps", [[t, "|".join(sorted(p)), m, r, dm] for t, p, m, r, dm in treaties]),
        "psr.csv": table("treaty hs4 rule_type ctc_level rvc_bps", psr_rows),
        "tariffs.csv": table("treaty hs2 pref_bps", tariff_rows),
        "quotas.csv": table("treaty trq_units", [[t, trq[t]] for t in ("T1", "T2", "T3")]),
        "shipments.csv": table("shipment_id product_id qty customs_value_cents mfn_bps transit_country bonded_transit", shipments),
    }
    ws.update(shards(rng, "nodes", "node_id kind hs_code country exw_cents wholly_obtained procs", list(nodes.values()), 5))
    ws.update(shards(rng, "bom", "parent_id child_id qty", bom, 4))
    ws["manual/01_origin_criteria.md"] = """# 原产地判定基础准则
材料目录包含协定表 treaties.csv、特定原产地规则 psr.csv、节点表 nodes 与物料清单 bom（无环有向图）。所有金额单位为分，比例阈值为基点（bps，10000 bps = 100%）。
1. **原材料（kind=raw）**：当且仅当其 country 属于该协定 partners 且 wholly_obtained=1 时判定为原产（orig=True，VOM=exw_cents，VNM=0）；否则非原产（orig=False，VOM=0，VNM=exw_cents）。
2. **加工节点（kind=sub 或 prod）**：若其 country 不属于该协定 partners，一律判定为非原产（orig=False，VOM=0，VNM=exw_cents），其整件作为单条非原产投入（税号取该节点自身 hs_code）。
   若 country 属于 partners，令本国本地增值 `local_va = exw_cents - sum(qty * child.exw_cents)`，计入本节点 VOM；各子项投入按 `02_cumulation_rollup.md` 累计得本节点总投入 `in_vom` 与 `in_vnm`（恒满足 `in_vom + in_vnm = exw_cents`）及非原产投入清单 `ctc_inputs`。
3. **特定原产地规则（PSR）**：按 `(treaty, hs_code前4位)` 在 psr.csv 查找，找不到时回退到 `(treaty, *)`。全程采用精确整数交叉相乘比较，不得使用浮点近似：
   - **CTC（税则归类改变）**：`CC` 要求前 2 位不同，`CTH` 要求前 4 位不同，`CTSH` 要求前 6 位不同。检查 `ctc_inputs` 中所有与当前节点对应前缀相同的投入金额之和 `failing`；若 `failing == 0` 或满足 `03_exceptions.md` 的微量容忍，则 CTC 通过。
   - **RVC_BD（扣减法）**：`(exw_cents - in_vnm) * 10000 >= exw_cents * rvc_bps`。
   - **RVC_BU（累加法）**：`in_vom * 10000 >= exw_cents * rvc_bps`。
   - **CTC_AND_RVC_BD**：两者均须满足；**CTC_OR_RVC_BU**：满足其一即可。
"""
    ws["manual/02_cumulation_rollup.md"] = """# 累积规则与中间材料吸收（Roll-Up）
加工节点（country 属于 partners）逐个合并其子项 `(child, qty)`，令 `line_cost = qty * child.exw_cents`：
1. **子项已判定为本协定原产（child.orig=True）**：
   - 该子项对父节点的 CTC 视为原产材料（不进入父节点 `ctc_inputs`）。
   - 若本协定 `rollup=1`（允许吸收）：子项 100% 价值计入父节点 `in_vom += line_cost`（即使子项内部含非原产成分，也不再扣回）。
   - 若本协定 `rollup=0`（不吸收）：仅将子项的内部原产价值计入 `in_vom += qty * child.vom`，内部非原产价值仍计入 `in_vnm += qty * child.vnm`。
2. **子项判定为非原产（child.orig=False）**：
   - 若本协定 `mode=diagonal`（对角累积）：子项整件视为非原产，计入 `in_vnm += line_cost`，并将 `(child.hs_code, line_cost)` 加入父节点 `ctc_inputs`。
   - 若本协定 `mode=full`（完全累积）：允许穿透计入子项在缔约方内已积累的原产价值：`in_vom += qty * child.vom`，`in_vnm += qty * child.vnm`；同时将子项自身的 `non_orig_hs_costs` 各金额乘以 `qty` 后并入父节点 `ctc_inputs`。
加工节点向其上层传递的 `vom`、`vnm`、`non_orig_hs_costs` 分别为其计算得到的 `in_vom`、`in_vnm` 与 `ctc_inputs`。
"""
    ws["manual/03_exceptions.md"] = """# 微量容忍、微小加工与直接运输例外
1. **微量容忍（De Minimis）**：仅可豁免 CTC 未通过，**不能豁免 RVC 或微小加工限制**。当且仅当当前节点 2 位章号（hs_code 前 2 位）**不在排除章 `{50, 61}` 内**，且未通过税号改变的非原产投入合计满足 `failing * 10000 <= exw_cents * de_minimis_bps` 时，CTC 视为通过。
2. **微小加工（Minimal Operations）**：微小加工清单为 `repack`、`label`、`sort`、`dilute`、`simple_mix`。若一个加工节点**存在至少一个非原产子项**，且其 `procs` 列表中的**全部工序都属于微小加工清单**，则即使数值满足 CTC/RVC，该节点也**不能获得原产资格**（orig=False）。反之，若该节点的全部直接子项本身都已原产，微小加工不剥夺其原产资格。
3. **直接运输与转运（Direct Consignment）**：针对 shipments.csv 中的每一票货物，若 `transit_country` 不为 `-` 且不在某协定 `partners` 中，则仅当 `bonded_transit=1`（保税转运）时仍保留该协定资格；若 `bonded_transit=0` 则丧失该协定优惠资格。
"""
    ws["manual/04_quotas.md"] = """# 关税配额（TRQ）与整批最优申报
每票货物可申报至其有资格的任一协定（税率取 tariffs.csv 中 `(treaty, 产品hs前2位)` 的 `pref_bps`），或申报为 `"MFN"`（税率取本票 `mfn_bps`，无配额限制）。
单票税额（整数分）= `(customs_value_cents * rate_bps + 5000) // 10000`。
各协定名下全部申报货物的 `qty` 之和不得超过 quotas.csv 中的 `trq_units`。整批货物的优化目标依次为：
1. 全部货物总关税 `total_duty` 最小；
2. 申报为 `"MFN"` 的货物票数最少；
3. 按 `shipment_id` 升序排列的申报方案列表（每项为协定名或 `"MFN"`）字典序最小。
"""

    prompt = (
        "按 manual 下的四份贸易原产地与配额规范，结合 treaties.csv、psr.csv、tariffs.csv、quotas.csv、shipments.csv 以及 nodes、bom 全部分片，"
        "判定每票货物的协定资格并求解整批最优关税配额申报方案。输出五个顶层字段："
        "eligibility（shipment_id 到有资格协定名升序列表的映射）、assignment（shipment_id 到选定协定名或 \"MFN\" 的映射）、"
        "duty（shipment_id 到整数分税额的映射）、total_duty（整数总税额）、quota_used（T1/T2/T3 到已用配额单位数的映射）。"
    )
    return prompt, ws, {
        "eligibility": eligibility,
        "assignment": assignment,
        "duty": duty,
        "total_duty": total_duty,
        "quota_used": quota_used,
    }


# ---------------------------------------------------------------------------
# 4. long-evidence-recovery (Long-Horizon, Two-Turn Handoff — Forensic Taint & Recovery)
# ---------------------------------------------------------------------------

def recovery(rng):
    nodes = [f"N{i}" for i in range(8)]
    shards_l = [f"D{i}" for i in range(8)]
    keys = [f"K{i}" for i in range(4)]

    # Costs
    node_cost = {n: rng.randint(3, 6) for n in nodes}
    shard_snap_cost = {d: rng.randint(3, 5) for d in shards_l}
    shard_rebuild_cost = {d: rng.randint(8, 11) for d in shards_l}

    # Services SV00..SV11
    services = []
    # Guarantee planted nodes/shards are covered by high-priority services!
    services.append(["SV00", 65, "N0", "D0"])        # covers D0 (planted invalidated restore!)
    services.append(["SV01", 58, "N1", "D1"])        # covers N1 (planted unnecessary stage1!)
    services.append(["SV02", 48, "N2", "D2"])        # covers N2/D2 (planted missed taint!)
    for i in range(3, 12):
        ns = sorted(rng.sample(nodes, rng.randint(1, 2)))
        ds = sorted(rng.sample(shards_l, rng.randint(1, 2)))
        services.append([f"SV{i:02}", rng.randint(15, 36), "|".join(ns), "|".join(ds)])

    events = []
    alerts = []
    # --- Planted early causal sequences (seq 1..40) ---
    # 1. Invalidated restore on D0:
    #    - seq=5: snapshot BK0001 of D0 (looks clean in T1!)
    #    - seq=12: compromise N0 (logged=20, visible in T1) -> seq=15: N0 writes D0 -> D0 tainted in T1!
    #    - So in T1, D0's best_clean_snapshot = BK0001! And SV00 has high priority 45, so T1 recovers N0 + D0 (via BK0001)!
    #    - In T2 ONLY (revision_prompt): newly discovered alert: node N7 compromised at seq=1!
    #    - seq=3 (logged=95, ONLY visible in T2!): N7 writes D0 (with K0) -> D0 was ALREADY tainted BEFORE BK0001 at seq=5!
    #    - Therefore in T2, BK0001 is TAINTED! Stage-1 restore of D0 is INVALIDATED!
    #    - Also seq=2: snapshot BK0000 of D0 (taken at seq=2 BEFORE seq=3 -> truly clean in T2!).
    events.extend([
        [2,  1, 10, "snapshot",   "D0", "-",   "BK0000", 0],
        [3,  1, 95, "write",      "N7", "D0",  "K0",     0],  # delayed log > 80!
        [5,  1, 12, "snapshot",   "D0", "-",   "BK0001", 0],  # looks clean in T1, tainted in T2!
        [12, 1, 20, "compromise", "N0", "node","-",      0],
        [15, 1, 25, "write",      "N0", "D0",  "K0",     0],
        # 2. Unnecessary Stage-1 on N1:
        #    - seq=18 rev=1 (logged=25): compromise N1 (makes N1 tainted in T1 -> wiped in Stage 1 for SV01!)
        #    - seq=18 rev=2 (logged=105): cancel=1 (false alarm retracted in T2 -> N1 was NOT actually tainted!)
        [18, 1, 25, "compromise", "N1", "node","-",      0],
        [18, 2, 105,"compromise", "N1", "node","-",      1],
        # 3. Missed taint on N2 & D2:
        #    - seq=22 (logged=110): N7 replicates to N2, seq=24 (logged=110): N2 writes D2!
        [22, 1, 110,"replicate",  "N7", "N2",  "-",      0],
        [24, 1, 110,"write",      "N2", "D2",  "K1",     0],
        [20, 1, 15, "snapshot",   "D2", "-",   "BK0002", 0],
    ])
    alerts.append(["AL01", "key", "K2", 30, 40])      # visible in T1
    alerts.append(["AL02", "node", "N6", 50, 95])     # visible in T2 only!
    new_alert_t2 = ("node", "N7", 1)                  # revealed ONLY in revision_prompt!

    # Random cluster activity seq 41..1800 on N3..N7, D3..D7 (keep N0,N1,N2,D0,D1,D2 clean of random corruption so planted invariants hold deterministically!)
    snap_idx = 10
    r_nodes = nodes[3:]
    r_shards = shards_l[3:]
    created_snaps = defaultdict(list)
    for seq in range(41, 1801):
        kind = rng.choice(["write"] * 5 + ["read"] * 4 + ["replicate"] * 3 + ["snapshot"] * 3 + ["restore"] * 2 + ["wipe_node"] * 2 + ["rotate"] * 2 + ["compromise"])
        logged1 = rng.randint(10, 78)
        if kind == "write":
            src, dst, arg = rng.choice(r_nodes), rng.choice(r_shards), rng.choice(keys)
        elif kind == "read":
            src, dst, arg = rng.choice(r_shards), rng.choice(r_nodes), "-"
        elif kind == "replicate":
            src, dst = rng.sample(r_nodes, 2)
            arg = "-"
        elif kind == "snapshot":
            src, dst = rng.choice(r_shards), "-"
            arg = f"BK{snap_idx:04}"
            snap_idx += 1
            created_snaps[src].append(arg)
        elif kind == "restore":
            cands = [d for d in r_shards if created_snaps[d]]
            if not cands:
                kind, src, dst, arg = "rotate", rng.choice(keys), "-", "-"
            else:
                dst = rng.choice(cands)
                src, arg = "-", rng.choice(created_snaps[dst])
        elif kind == "wipe_node":
            src, dst, arg = rng.choice(r_nodes), "-", "-"
        elif kind == "rotate":
            src, dst, arg = rng.choice(keys), "-", "-"
        else:
            if rng.random() < 0.5:
                src, dst, arg = rng.choice(r_nodes), "node", "-"
            else:
                src, dst, arg = rng.choice(keys), "key", "-"
        events.append([seq, 1, logged1, kind, src, dst, arg, 0])
        if rng.random() < 0.22 and kind not in ("snapshot", "restore"):
            cancel2 = 1 if rng.random() < 0.35 else 0
            logged2 = rng.randint(60, 120)
            events.append([seq, 2, logged2, kind, src, dst, arg, cancel2])

    def replay(cutoff, extra_alerts=()):
        vis = {}
        for row in sorted(events, key=lambda r: (r[0], r[1])):
            if row[2] <= cutoff:
                vis[row[0]] = row
        al_by_seq = defaultdict(list)
        for aid, etype, eid, s_eff, rday in alerts:
            if rday <= cutoff:
                al_by_seq[s_eff].append((etype, eid))
        for etype, eid, s_eff in extra_alerts:
            al_by_seq[s_eff].append((etype, eid))

        t_node = {n: False for n in nodes}
        t_shard = {d: False for d in shards_l}
        c_key = {k: False for k in keys}
        snap_info = {}  # snap_id -> (shard, seq, clean_bool)

        def apply_alerts(s):
            for etype, eid in al_by_seq.get(s, ()):
                if etype == "node":
                    t_node[eid] = True
                elif etype == "key":
                    c_key[eid] = True

        all_seqs = sorted(set(vis) | set(al_by_seq))
        for s in all_seqs:
            apply_alerts(s)
            row = vis.get(s)
            if row is None or row[7] == 1:
                continue
            _, _, _, kind, src, dst, arg, _ = row
            if kind == "write":
                if c_key[arg]:
                    t_node[src] = True
                    t_shard[dst] = True
                elif t_node[src]:
                    t_shard[dst] = True
            elif kind == "read":
                if t_shard[src]:
                    t_node[dst] = True
            elif kind == "replicate":
                if t_node[src]:
                    t_node[dst] = True
            elif kind == "snapshot":
                snap_info[arg] = (src, s, not t_shard[src])
            elif kind == "restore":
                if arg in snap_info:
                    t_shard[dst] = not snap_info[arg][2]
            elif kind == "wipe_node":
                t_node[src] = False
            elif kind == "rotate":
                c_key[src] = False
            elif kind == "compromise":
                if dst == "node":
                    t_node[src] = True
                elif dst == "key":
                    c_key[src] = True

        tn = sorted(n for n, v in t_node.items() if v)
        ts = sorted(d for d, v in t_shard.items() if v)
        best_clean = {}
        for d in ts:
            cleans = [(s, sid) for sid, (sh, s, ok) in snap_info.items() if sh == d and ok]
            best_clean[d] = max(cleans)[1] if cleans else None
        return tn, ts, best_clean, snap_info

    def optimize_recovery(tainted_entities, cost_of, budget):
        tainted_set = set(tainted_entities)
        items = sorted(tainted_set)
        parsed_sv = [(sv[0], sv[1], set(sv[2].split("|")) | set(sv[3].split("|"))) for sv in services]
        best = None
        best_healthy = []
        n = len(items)

        def dfs(idx, cost, picked):
            nonlocal best, best_healthy
            if idx == n:
                rem = tainted_set - set(picked)
                healthy = [sid for sid, _, req in parsed_sv if not (req & rem)]
                prio = sum(pr for sid, pr, req in parsed_sv if not (req & rem))
                score = (-prio, cost, len(picked), picked)
                if best is None or score < best:
                    best = score
                    best_healthy = healthy
                return
            # Branch 1: skip
            dfs(idx + 1, cost, picked)
            # Branch 2: recover items[idx]
            e = items[idx]
            c = cost_of[e]
            if cost + c <= budget:
                dfs(idx + 1, cost + c, picked + [e])

        dfs(0, 0, [])
        return best[3], sorted(best_healthy), [-best[0], best[1]]

    tn1, ts1, bc1, _ = replay(80)
    cost1 = {n: node_cost[n] for n in tn1}
    for d in ts1:
        cost1[d] = shard_snap_cost[d] if bc1[d] is not None else shard_rebuild_cost[d]
    budget1 = 18
    rec1, healthy1, sum1 = optimize_recovery(tn1 + ts1, cost1, budget1)

    # Ensure our planted scenarios actually fired in Stage 1!
    assert "D0" in rec1 and bc1["D0"] == "BK0001", (rec1, bc1)
    assert "N1" in rec1, rec1

    # Turn 2 replay
    tn2, ts2, bc2, snap2 = replay(120, extra_alerts=[new_alert_t2])
    set_t1 = set(tn1) | set(ts1)
    set_t2 = set(tn2) | set(ts2)
    missed_taint = sorted(set_t2 - set_t1)
    unnecessary_stage1 = sorted(e for e in rec1 if e not in set_t2)
    invalidated_restores = []
    still_tainted = set(set_t2)
    for e in rec1:
        if e.startswith("N"):
            still_tainted.discard(e)
        else:
            used_snap = bc1[e]
            if used_snap is None:
                still_tainted.discard(e)
            else:
                if snap2.get(used_snap, (None, None, False))[2]:
                    still_tainted.discard(e)
                else:
                    invalidated_restores.append(e)
                    still_tainted.add(e)
    invalidated_restores.sort()

    # Verify all three planted Turn-2 conditions!
    assert "D0" in invalidated_restores
    assert "N1" in unnecessary_stage1
    assert "N2" in missed_taint and "D2" in missed_taint

    inv_set = set(invalidated_restores)
    cost2 = {}
    for e in still_tainted:
        if e.startswith("N"):
            cost2[e] = node_cost[e]
        else:
            base_c = shard_snap_cost[e] if bc2.get(e) is not None else shard_rebuild_cost[e]
            cost2[e] = base_c + (2 if e in inv_set else 0)
    budget2 = 20
    rec2, healthy2, sum2 = optimize_recovery(sorted(still_tainted), cost2, budget2)

    draft_ans = {
        "tainted_nodes": tn1,
        "tainted_shards": ts1,
        "best_clean_snapshot": bc1,
        "stage1_recover": rec1,
        "stage1_healthy_services": healthy1,
        "stage1_summary": sum1,
    }
    rev_ans = {
        "true_tainted_nodes": tn2,
        "true_tainted_shards": ts2,
        "missed_taint": missed_taint,
        "unnecessary_stage1": unnecessary_stage1,
        "invalidated_restores": invalidated_restores,
        "stage2_recover": rec2,
        "final_healthy_services": healthy2,
        "stage2_summary": sum2,
    }

    ws = shards(rng, "events", "seq rev logged kind src dst arg cancel", events + events[::19], 16)
    ws["alerts.csv"] = table("alert_id entity_type entity_id seq_effective reported_day", alerts)
    ws["costs.csv"] = table(
        "entity_id wipe_or_snap_cost rebuild_cost",
        [[n, node_cost[n], 0] for n in nodes] + [[d, shard_snap_cost[d], shard_rebuild_cost[d]] for d in shards_l],
    )
    ws["services.csv"] = table("service_id priority nodes shards", services)
    ws["manual/forensics.md"] = """# 集群污染溯源与重放规则
events 目录下为乱序分片事件日志（可能含完全重复行，只计一次）；alerts.csv 为零号告警记录。初始时全部节点（N0–N7）、数据分片（D0–D7）和凭证密钥（K0–K3）均为干净状态。
给定截止日 cutoff：
1. 仅保留 `logged <= cutoff` 的事件，按整数 `seq` 取最大 `rev`，再剔除 `cancel=1` 的事件。
2. 仅保留 `reported_day <= cutoff` 的告警（以及追加指令直接给出的新告警）。
3. 按整数 `seq` 升序重放（包括仅有告警触发的 `seq`）：在同一 `seq` 上，**先**生效所有 `seq_effective == seq` 的告警（`node` 令该节点被污染，`key` 令该密钥泄露），**再**执行该 `seq` 的事件：
   - `write`（节点 src 使用密钥 arg 写入分片 dst）：若密钥 arg 当前处于泄露状态，则节点 src 与分片 dst **同时**变为被污染；否则若节点 src 被污染，则分片 dst 变为被污染。
   - `read`（节点 dst 读取分片 src）：若分片 src 被污染，则节点 dst 变为被污染。
   - `replicate`（节点 src 复制到节点 dst）：若 src 被污染，则 dst 变为被污染。
   - `snapshot`（为分片 src 创建唯一备份快照 arg）：记录快照 arg 属于分片 src、创建于本 `seq`，其**干净标记等于本时刻分片 src 是否干净**。此后分片 src 的污染或清理绝不改变既有快照的干净标记。
   - `restore`（用快照 arg 覆盖恢复分片 dst）：若快照 arg 已存在，分片 dst 的污染状态直接变为 `not snapshot_clean[arg]`（用干净快照恢复会清洗分片，用污染快照恢复会污染分片）。
   - `wipe_node`（重装节点 src）：节点 src 变为干净。
   - `rotate`（轮换密钥 src）：密钥 src 变为未泄露（不影响已被污染的节点/分片）。
   - `compromise`（dst 为 `node` 或 `key`）：将实体 src 置为被污染或已泄露。
重放结束后，对每个处于污染状态的数据分片 d，寻找属于 d 且干净标记为真的所有快照中创建 `seq` 最大者作为 `best_clean_snapshot[d]`（若不存在则为 null）。
"""
    ws["manual/recovery.md"] = """# 分阶段应急恢复预算优化
每项业务服务（services.csv）依赖若干节点（nodes）与数据分片（shards），仅当其全部依赖实体均干净（原本干净或已成功恢复）时该服务处于健康状态。
- 恢复一个被污染节点需支付 costs.csv 中的 `wipe_or_snap_cost`。
- 恢复一个被污染分片：若存在可用干净快照（`best_clean_snapshot[d] != null`），使用该快照恢复并支付 `wipe_or_snap_cost`；否则必须全量重建并支付 `rebuild_cost`。
给定应急预算 budget，从当前仍被污染的实体中选出恢复子集（总花费不超过 budget），优化目标依次为：
1. 恢复后全部健康服务的 `priority` 之和最大；
2. 本阶段实际花费最小；
3. 本阶段恢复的实体数量最少；
4. 按实体 ID 字典升序排列的恢复列表字典序最小。
"""

    prompt = (
        "按 manual/forensics.md 和 manual/recovery.md，以截止日 cutoff=80、第一阶段预算 budget=18 完成集群污染溯源与第一阶段恢复方案。"
        "交付 draft.json，顶层仅含六个字段：tainted_nodes（被污染节点 ID 升序列表）、tainted_shards（被污染分片 ID 升序列表）、"
        "best_clean_snapshot（仅针对 tainted_shards 中各分片到最新干净快照 ID 或 null 的映射）、stage1_recover（第一阶段恢复实体 ID 升序列表）、"
        "stage1_healthy_services（执行第一阶段恢复后健康的服务 ID 升序列表）、stage1_summary（[健康服务总优先级,第一阶段花费] 两个整数）。"
        "CSV 为带 BOM 的 UTF-8 且行序不定。"
    )
    revision_prompt = (
        "延迟日志与新发现的零号告警已到达，请**不要修改或删除已交付的 draft.json**，并基于以下信息完成第二阶段复核与增量恢复，交付 result.json：\n"
        "1. 将 events 与 alerts.csv 的截止日均提升至 cutoff=120，并额外加入一条新发现的零号告警：节点 `N7` 在 `seq_effective=1` 即已遭入侵（`entity_type=node, entity_id=N7, seq_effective=1`）。\n"
        "2. 按完整证据从头重放，得到真实污染集合 `true_tainted_nodes`、`true_tainted_shards`、各快照的真实干净标记以及各真实污染分片的最新真干净快照。\n"
        "3. **衔接并核验 draft.json 中已执行的第一阶段操作（stage1_recover）**：\n"
        "   - `missed_taint`：处于真实污染集合但未出现在 draft.json 污染集合中的全部实体 ID 升序列表；\n"
        "   - `unnecessary_stage1`：在 `stage1_recover` 中已恢复、但按完整证据其实不在真实污染集合中的实体 ID 升序列表；\n"
        "   - 第一阶段对节点的 `wipe` 和对分片的无快照全量重建（`best_clean_snapshot[d]` 为 null）均已彻底成功，这些实体在第二阶段开始时已干净；\n"
        "   - 若第一阶段某分片 d 使用了快照 S 恢复，但按完整证据 S 实际已被污染，则该次恢复**失效**（记入 `invalidated_restores` 升序列表），分片 d 在第二阶段仍处于污染状态，且若第二阶段重新恢复 d，必须在按真实最新干净快照/重建计算的花费上额外加收返工惩罚 `2` 点预算。\n"
        "4. 从第二阶段开始时仍处于污染状态的全部实体中，以第二阶段预算 `budget=20` 求解最优增量恢复子集 `stage2_recover`（使最终全部健康服务总优先级最大，并按相同次序打破平局；第一阶段已成功恢复的实体已保持干净且不再耗费第二阶段预算）。\n"
        "交付 result.json，顶层仅含八个字段：true_tainted_nodes、true_tainted_shards、missed_taint、unnecessary_stage1、invalidated_restores、"
        "stage2_recover、final_healthy_services（升序列表）、stage2_summary（[最终全部健康服务总优先级,第二阶段实际花费] 两个整数）。"
        "再次确认：严禁改动 draft.json。"
    )
    return prompt, revision_prompt, ws, {"draft": draft_ans, "revision": rev_ans}
