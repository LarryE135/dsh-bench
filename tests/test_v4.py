"""Independent offline verification of agent_v4 tasks, two-turn handoff, and seed rotation."""

import csv
import json
import re
import subprocess
import sys
import threading
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

import openpyxl
import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
sys.path.insert(0, str(ROOT / "bench"))
sys.path.insert(0, str(ROOT / "tools"))
import answers
import external_suite
import grade
import handoff
import leakcheck
import prompting
import scorecard
import suites


def read_csv_rows(ws, pattern):
    for f in sorted(ws.glob(pattern)):
        with f.open(encoding="utf-8-sig", newline="") as fh:
            it = csv.reader(fh)
            next(it)
            yield from it


def test_agent_v4_roster_and_fingerprints():
    s = suites.load_suite("agent-v4")
    ids = s["task_ids"]
    assert len(ids) == 8 and len(set(ids)) == 8
    tasks = {tid: external_suite.load_task_dir(TASKS / tid) for tid in ids}
    assert Counter(t["dimension"] for t in tasks.values()) == dict.fromkeys(
        ["编程", "日常办公", "知识", "长任务注意力"], 2
    )
    two_turn = [tid for tid, t in tasks.items() if "revision_prompt" in t]
    assert len(two_turn) == 3
    for tid, t in tasks.items():
        assert t["batch"] == "agent_v4" and t["role"] == "suite" and "CC0" in t["license"]
        assert scorecard.axis_of(tid)
        assert t["timeout_s"] == 1800
        assert leakcheck.HARD_RX.search(tid)
        p1 = prompting.render(t)
        assert not leakcheck.HARD_RX.search(p1) and not leakcheck.SOFT_RX.search(p1)
        p2 = prompting.revision(t)
        if p2:
            assert not leakcheck.HARD_RX.search(p2) and not leakcheck.SOFT_RX.search(p2)
        assert not leakcheck.check_task(str(TASKS / tid))
    # Cluster pairing with v3 ancestors
    assert tasks["code-repo-grid-1"]["cluster"] == "code-repo-grid"
    assert tasks["long-evidence-transit-4101"]["cluster"] == "long-evidence-transit"
    # Revision prompt participates in task fingerprint
    t_rev = dict(tasks[two_turn[0]])
    sha1 = external_suite.task_fingerprint(t_rev)
    t_rev["revision_prompt"] += " 追加测试"
    assert external_suite.task_fingerprint(t_rev) != sha1


def test_handoff_protocol_edges(tmp_path):
    # 1. Normal two-turn flow preserves draft and collects revision
    w = tmp_path / "w1"
    w.mkdir()
    ev = tmp_path / "ev.jsonl"
    er = tmp_path / "err.txt"
    calls = []

    def invoke_ok(argv, budget, out, err):
        calls.append(argv[-1])
        Path(out).write_text(f"turn {len(calls)}\n", encoding="utf-8")
        Path(err).write_text("", encoding="utf-8")
        if len(calls) == 1:
            (w / "draft.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
        else:
            (w / "result.json").write_text(json.dumps({"b": 2}), encoding="utf-8")
        return "ok"

    st, ans, info = handoff.run_pair(invoke_ok, ["dsh", "--json", "P1"], str(w), 60, str(ev), str(er), "P2", None)
    assert st == "ok" and calls == ["P1", "P2"]
    assert ans == {"draft": {"a": 1}, "revision": {"b": 2}}
    assert info["retained"] and info["draft_valid"] and info["revision_valid"] and len(info["phases"]) == 2
    assert "turn 1" in ev.read_text(encoding="utf-8") and "turn 2" in ev.read_text(encoding="utf-8")

    # 2. Tampering draft.json on turn 2 nullifies draft even if valid JSON
    w2 = tmp_path / "w2"
    w2.mkdir()
    def invoke_tamper(argv, budget, out, err):
        Path(out).write_text("", encoding="utf-8")
        Path(err).write_text("", encoding="utf-8")
        if argv[-1] == "P1":
            (w2 / "draft.json").write_text(json.dumps({"a": 1}), encoding="utf-8")
        else:
            (w2 / "draft.json").write_text(json.dumps({"a": 999}), encoding="utf-8")
            (w2 / "result.json").write_text(json.dumps({"b": 2}), encoding="utf-8")
        return "ok"

    st2, ans2, info2 = handoff.run_pair(invoke_tamper, ["dsh", "--json", "P1"], str(w2), 60, str(tmp_path / "e2"), str(tmp_path / "r2"), "P2", None)
    assert st2 == "ok" and not info2["retained"] and ans2["draft"] is None and ans2["revision"] == {"b": 2}

    # 3. Float values rejected by handoff.snapshot
    w3 = tmp_path / "w3"
    w3.mkdir()
    (w3 / "draft.json").write_text('{"x": 1.5}', encoding="utf-8")
    assert handoff.snapshot(str(w3))[0] is None

    # 4. Stop event between turns skips turn 2 and marks interrupted
    w4 = tmp_path / "w4"
    w4.mkdir()
    stop = threading.Event()
    called = []
    def invoke_stop(argv, budget, out, err):
        called.append(argv[-1])
        Path(out).write_text("", encoding="utf-8")
        Path(err).write_text("", encoding="utf-8")
        (w4 / "draft.json").write_text('{"a": 1}', encoding="utf-8")
        stop.set()
        return "ok"

    st4, ans4, info4 = handoff.run_pair(invoke_stop, ["dsh", "--json", "P1"], str(w4), 60, str(tmp_path / "e4"), str(tmp_path / "r4"), "P2", stop)
    assert st4 == "interrupted" and called == ["P1"] and ans4["revision"] is None and len(info4["phases"]) == 1


# ------------------ Independent second-implementation oracles ------------------

def oracle_budgetrev(ws, rev_prompt):
    extra_voids = set(re.findall(r"O\d{4}", rev_prompt))
    assert len(extra_voids) == 6
    vendors = {r[0]: tuple(map(int, r[1:])) for r in read_csv_rows(ws, "vendors.csv")}
    base_b = {r[0]: int(r[1]) for r in read_csv_rows(ws, "budgets.csv")}
    branches = sorted(base_b)
    projs = defaultdict(list)
    for pid, b, c, sl, ben, g, lk in read_csv_rows(ws, "projects.csv"):
        projs[b].append((pid, int(c), int(sl), int(ben), g, int(lk)))
    orders = list(read_csv_rows(ws, "orders/*.csv"))

    def rebates(cut, v2_delta, voids):
        best = {}
        for row in orders:
            oid, rv, lg = row[0], int(row[1]), int(row[2])
            if lg <= cut and (oid not in best or rv > int(best[oid][1])):
                best[oid] = row
        gross = Counter()
        for oid, _, _, b, q, v, amt, st in best.values():
            if st == "ok" and oid not in voids:
                gross[b, q, v] += int(amt)
        res = {}
        for b in branches:
            vals = []
            for q in ("Q1", "Q2"):
                s = 0
                for v, (t1, b1, t2, b2, cap) in vendors.items():
                    c = max(0, cap + (v2_delta if v == "V2" else 0))
                    g = gross[b, q, v]
                    # Independent Decimal half-up rounding check
                    num = Decimal(max(0, min(g, t2) - t1) * b1 + max(0, g - t2) * b2) / Decimal(10000)
                    raw = int(num.quantize(Decimal("1"), rounding="ROUND_HALF_UP"))
                    s += min(c, raw)
                vals.append(s)
            res[b] = vals
        return res

    def solve(buds, cap_slots, prev=None):
        prev = set(prev or ())
        # Recursive memoized DP over branches
        b_tables = []
        for b in branches:
            items = sorted(projs[b])
            lim = buds[b]
            best = {}

            def rec(i, sp, sl, ben, grps, picked):
                if sp > lim or sl > cap_slots:
                    return
                if i == len(items):
                    sc = (-ben, sp, sl, len(picked), picked)
                    if sl not in best or sc < best[sl]:
                        best[sl] = sc
                    return
                pid, c, s, be, g, lk = items[i]
                # skip
                if pid in prev:
                    if not lk:
                        rec(i + 1, sp + c // 4, sl, ben - 5, grps, picked)
                else:
                    rec(i + 1, sp, sl, ben, grps, picked)
                # take
                if g == "-" or g not in grps:
                    rec(i + 1, sp + c, sl + s, ben + be, grps | ({g} if g != "-" else set()), picked + [pid])

            rec(0, 0, 0, 0, frozenset(), [])
            b_tables.append(best)

        dp = {0: (0, 0, 0, 0, [])}
        for tbl in b_tables:
            nxt = {}
            for s0, v0 in dp.items():
                for s1, v1 in tbl.items():
                    if s0 + s1 <= cap_slots:
                        cand = (v0[0] + v1[0], v0[1] + v1[1], v0[2] + v1[2], v0[3] + v1[3], v0[4] + v1[4])
                        if (s0 + s1) not in nxt or cand < nxt[s0 + s1]:
                            nxt[s0 + s1] = cand
            dp = nxt
        win = min(dp.values())
        return win[4], [-win[0], win[1], win[2]]

    r1 = rebates(60, 0, set())
    b1 = {b: base_b[b] + sum(r1[b]) for b in branches}
    f1, t1 = solve(b1, 30)
    r2 = rebates(100, -1500, extra_voids)
    b2 = {b: base_b[b] + sum(r2[b]) for b in branches}
    f2, t2 = solve(b2, 26, f1)
    s1, s2 = set(f1), set(f2)
    return {
        "draft": {"rebates": r1, "budgets": b1, "funded": f1, "totals": t1},
        "revision": {
            "rebates": r2,
            "clawback": {b: [r2[b][0] - r1[b][0], r2[b][1] - r1[b][1]] for b in branches},
            "budgets": b2,
            "funded": f2,
            "kept": sorted(s1 & s2),
            "cancelled": sorted(s1 - s2),
            "added": sorted(s2 - s1),
            "totals": t2,
        },
    }


def oracle_statute(ws, rev_prompt):
    revoked_m = re.search(r"废止公告规则\s+([A-Z0-9,\s]+?)（", rev_prompt)
    revoked_set = {x.strip() for x in revoked_m.group(1).split(",")}
    rules = list(read_csv_rows(ws, "rules/*.csv"))
    ovs = list(read_csv_rows(ws, "overrides/*.csv"))
    cases = list(read_csv_rows(ws, "cases.csv"))
    derived = {"exempt", "restricted", "fasttrack", "audit", "flagged", "approve", "deny"}
    opp = {"approve": "deny", "deny": "approve", "exempt": "restricted", "restricted": "exempt", "fasttrack": "audit", "audit": "fasttrack"}
    trank = {"statute": 3, "regulation": 2, "bulletin": 1}

    def eval_one(c, v2):
        cid, area, cat, day, asof, fstr = c[0], c[1], c[2], int(c[3]), int(c[4]), c[5]
        facts = set(fstr.split("|")) if fstr != "-" else set()
        am = v2 and asof >= 50 and day >= 30
        rlist = list(rules) + ([["R999", "statute", "*", "*", "30", "100", "50", "p_gf_blk", "-", "deny"]] if am else [])
        app = {}
        for r in rlist:
            rid, tier, ra, rc, es, ee, pub, ps, ns, con = r
            if am and rid in revoked_set:
                continue
            if (ra == "*" or area.startswith(ra)) and (rc == "*" or rc == cat) and int(es) <= day < int(ee) and int(pub) <= asof:
                app[rid] = (trank[tier], 0 if ra == "*" else len(ra), int(rc != "*"), int(pub),
                            [] if ps == "-" else ps.split("|"), [] if ns == "-" else ns.split("|"), con, tier)
        latest = {}
        for sq, a, b, po, si, md in ovs:
            if int(po) <= asof and int(si) <= day:
                k = (a, b)
                key = (int(po), int(sq))
                if k not in latest or key > latest[k][0]:
                    latest[k] = (key, md)
        atk = defaultdict(set)
        for (a, b), (_, md) in latest.items():
            if md == "defeat" and a in app and b in app:
                atk[b].add(a)
        for a, ia in app.items():
            for b, ib in app.items():
                if a < b and opp.get(ia[6]) == ib[6]:
                    ka = ia[:4] if am else ia[:3]
                    kb = ib[:4] if am else ib[:3]
                    if ka >= kb:
                        atk[b].add(a)
                    if kb >= ka:
                        atk[a].add(b)
        # Independent alternating-fixpoint computation:
        # Start with T_r = empty, P_r = all applicable rules (possible rules), alternate until fixed point!
        T_r, P_r = set(), set(app)
        while True:
            T_p = {p for p in derived if any(r in T_r and app[r][6] == p for r in app)} | facts
            P_p = {p for p in derived if any(r in P_r and app[r][6] == p for r in app)} | facts
            new_T = {
                r for r, info in app.items()
                if all(p in T_p for p in info[4])
                and all(p not in P_p for p in info[5])
                and all(a not in P_r for a in atk[r])
            }
            new_P = {
                r for r, info in app.items()
                if all(p in P_p for p in info[4])
                and all(p not in T_p for p in info[5])
                and all(a not in T_r for a in atk[r])
            }
            if new_T == T_r and new_P == P_r:
                break
            T_r, P_r = new_T, new_P
        T_p = {p for p in derived if any(r in T_r and app[r][6] == p for r in app)}
        P_p = {p for p in derived if any(r in P_r and app[r][6] == p for r in app)}
        if "deny" in T_p:
            v = "deny"
        elif "approve" in T_p and "deny" not in P_p:
            v = "approve"
        elif ("approve" in P_p - T_p) or ("deny" in P_p - T_p):
            v = "escalate"
        else:
            v = "defer"
        stat_deny = any(r in T_r and app[r][6] == "deny" and app[r][7] == "statute" for r in app)
        return v, sorted(T_p), sorted(P_r - T_r), stat_deny

    d_cases = {}
    for c in cases:
        v, acc, und, _ = eval_one(c, False)
        d_cases[c[0]] = [v, acc, und]
    verdicts, gf, flip = {}, [], []
    for c in cases:
        cid, day = c[0], int(c[3])
        rv, _, und, sd = eval_one(c, True)
        v1 = d_cases[cid][0]
        fv = "grandfathered" if (v1 == "approve" and day < 60 and (rv in ("defer", "escalate") or (rv == "deny" and not sd))) else rv
        if fv == "grandfathered":
            gf.append(cid)
        if fv != v1:
            flip.append(cid)
        verdicts[cid] = [rv, fv, und]
    return {"draft": {"cases": d_cases}, "revision": {"verdicts": verdicts, "grandfathered": sorted(gf), "flipped": sorted(flip)}}


def oracle_origin(ws):
    treaties = {r[0]: (set(r[1].split("|")), r[2], int(r[3]), int(r[4])) for r in read_csv_rows(ws, "treaties.csv")}
    psr = {(r[0], r[1]): (r[2], r[3], int(r[4])) for r in read_csv_rows(ws, "psr.csv")}
    tariffs = {(r[0], r[1]): int(r[2]) for r in read_csv_rows(ws, "tariffs.csv")}
    quotas = {r[0]: int(r[1]) for r in read_csv_rows(ws, "quotas.csv")}
    nodes = {r[0]: (r[1], r[2], r[3], int(r[4]), int(r[5]), [] if r[6] == "-" else r[6].split("|")) for r in read_csv_rows(ws, "nodes/*.csv")}
    bom = defaultdict(list)
    for par, ch, q in read_csv_rows(ws, "bom/*.csv"):
        bom[par].append((ch, int(q)))
    min_ops = {"repack", "label", "sort", "dilute", "simple_mix"}
    excl = {"50", "61"}

    def eval_n(nid, t):
        kind, hs, c, exw, wo, procs = nodes[nid]
        partners, mode, rollup, dm = treaties[t]
        if kind == "raw":
            return (True, exw, 0, []) if (c in partners and wo == 1) else (False, 0, exw, [(hs, exw)])
        if c not in partners:
            return (False, 0, exw, [(hs, exw)])
        vom = exw - sum(q * nodes[ch][3] for ch, q in bom[nid])
        vnm = 0
        ctc_in = []
        all_o = True
        for ch, q in bom[nid]:
            co, cv, cn, clist = eval_n(ch, t)
            lc = q * nodes[ch][3]
            if co:
                if rollup:
                    vom += lc
                else:
                    vom += q * cv
                    vnm += q * cn
            else:
                all_o = False
                if mode == "full":
                    vom += q * cv
                    vnm += q * cn
                    ctc_in.extend((h, q * x) for h, x in clist)
                else:
                    vnm += lc
                    ctc_in.append((nodes[ch][1], lc))
        if (not all_o) and procs and all(p in min_ops for p in procs):
            return (False, vom, vnm, ctc_in)
        rt, lvl, rbps = psr.get((t, hs[:4]), psr[t, "*"])
        def ctc_ok():
            nch = {"CC": 2, "CTH": 4, "CTSH": 6}[lvl]
            fail = sum(x for h, x in ctc_in if h[:nch] == hs[:nch])
            return fail == 0 or (hs[:2] not in excl and fail * 10000 <= exw * dm)
        bd = (exw - vnm) * 10000 >= exw * rbps
        bu = vom * 10000 >= exw * rbps
        ok = {"CTC": ctc_ok, "RVC_BD": lambda: bd, "RVC_BU": lambda: bu, "CTC_AND_RVC_BD": lambda: ctc_ok() and bd, "CTC_OR_RVC_BU": lambda: ctc_ok() or bu}[rt]()
        return (ok, vom, vnm, ctc_in)

    ships = sorted(read_csv_rows(ws, "shipments.csv"), key=lambda r: r[0])
    elig = {}
    for sid, pid, qty, cval, mfn, tr, bond in ships:
        elig[sid] = [t for t in sorted(treaties) if eval_n(pid, t)[0] and (tr == "-" or tr in treaties[t][0] or int(bond) == 1)]

    # Memoized top-down search instead of bottom-up table
    from functools import lru_cache
    @lru_cache(None)
    def best(i, r1, r2, r3):
        if i == len(ships):
            return (0, 0, (), (0, 0, 0))
        sid, pid, qty_s, cval_s, mfn_s, _, _ = ships[i]
        qty, cval, mfn = int(qty_s), int(cval_s), int(mfn_s)
        hs2 = nodes[pid][1][:2]
        rem = (r1, r2, r3)
        cands = []
        d_mfn = (cval * mfn + 5000) // 10000
        tail = best(i + 1, r1, r2, r3)
        cands.append((d_mfn + tail[0], 1 + tail[1], ("MFN",) + tail[2], tail[3]))
        for idx, t in enumerate(("T1", "T2", "T3")):
            if t in elig[sid] and rem[idx] >= qty:
                nr = list(rem)
                nr[idx] -= qty
                d = (cval * tariffs[t, hs2] + 5000) // 10000
                tail = best(i + 1, nr[0], nr[1], nr[2])
                u = list(tail[3])
                u[idx] += qty
                cands.append((d + tail[0], tail[1], (t,) + tail[2], tuple(u)))
        return min(cands, key=lambda x: x[:3])

    tot, _, picks, used = best(0, quotas["T1"], quotas["T2"], quotas["T3"])
    assign, duty = {}, {}
    for (sid, pid, _, cval_s, mfn_s, _, _), ch in zip(ships, picks):
        assign[sid] = ch
        rate = int(mfn_s) if ch == "MFN" else tariffs[ch, nodes[pid][1][:2]]
        duty[sid] = (int(cval_s) * rate + 5000) // 10000
    return {"eligibility": elig, "assignment": assign, "duty": duty, "total_duty": tot, "quota_used": {"T1": used[0], "T2": used[1], "T3": used[2]}}


def oracle_recovery(ws):
    events = list(read_csv_rows(ws, "events/*.csv"))
    alerts = list(read_csv_rows(ws, "alerts.csv"))
    costs = {r[0]: (int(r[1]), int(r[2])) for r in read_csv_rows(ws, "costs.csv")}
    svs = [(r[0], int(r[1]), set(r[2].split("|")) | set(r[3].split("|"))) for r in read_csv_rows(ws, "services.csv")]

    def sim(cut, extra=()):
        best = {}
        for r in events:
            s, rv, lg = int(r[0]), int(r[1]), int(r[2])
            if lg <= cut and (s not in best or rv > int(best[s][1])):
                best[s] = r
        al = defaultdict(list)
        for _, et, ei, se, rd in alerts:
            if int(rd) <= cut:
                al[int(se)].append((et, ei))
        for et, ei, se in extra:
            al[se].append((et, ei))
        tn, td, ck, snaps = set(), set(), set(), {}
        for s in sorted(set(best) | set(al)):
            for et, ei in al.get(s, ()):
                (tn if et == "node" else ck).add(ei)
            r = best.get(s)
            if not r or int(r[7]) == 1:
                continue
            _, _, _, k, src, dst, arg, _ = r
            if k == "write":
                if arg in ck:
                    tn.add(src); td.add(dst)
                elif src in tn:
                    td.add(dst)
            elif k == "read" and src in td:
                tn.add(dst)
            elif k == "replicate" and src in tn:
                tn.add(dst)
            elif k == "snapshot":
                snaps[arg] = (src, s, src not in td)
            elif k == "restore" and arg in snaps:
                if snaps[arg][2]:
                    td.discard(dst)
                else:
                    td.add(dst)
            elif k == "wipe_node":
                tn.discard(src)
            elif k == "rotate":
                ck.discard(src)
            elif k == "compromise":
                (tn if dst == "node" else ck).add(src)
        bc = {d: max(((s, sid) for sid, (sh, s, ok) in snaps.items() if sh == d and ok), default=(None, None))[1] for d in sorted(td)}
        return sorted(tn), sorted(td), bc, snaps

    def opt(items, cost_map, bud):
        items = sorted(items)
        tset = set(items)
        best = None
        for mask in range(1 << len(items)):
            picked = [items[i] for i in range(len(items)) if mask >> i & 1]
            c = sum(cost_map[e] for e in picked)
            if c > bud:
                continue
            rem = tset - set(picked)
            healthy = sorted(sid for sid, _, req in svs if not (req & rem))
            pr = sum(p for _, p, req in svs if not (req & rem))
            sc = (-pr, c, len(picked), picked)
            if best is None or sc < best[0]:
                best = (sc, healthy)
        sc, healthy = best
        return sc[3], healthy, [-sc[0], sc[1]]

    tn1, td1, bc1, _ = sim(80)
    c1 = {e: costs[e][0] if (e.startswith("N") or bc1[e] is not None) else costs[e][1] for e in tn1 + td1}
    r1, h1, s1 = opt(tn1 + td1, c1, 18)
    tn2, td2, bc2, snaps2 = sim(120, [("node", "N7", 1)])
    st1, st2 = set(tn1 + td1), set(tn2 + td2)
    missed = sorted(st2 - st1)
    unnec = sorted(e for e in r1 if e not in st2)
    inval = []
    rem = set(st2)
    for e in r1:
        if e.startswith("N") or bc1[e] is None or snaps2.get(bc1[e], (None, None, False))[2]:
            rem.discard(e)
        else:
            inval.append(e)
            rem.add(e)
    inval.sort()
    c2 = {}
    for e in rem:
        if e.startswith("N"):
            c2[e] = costs[e][0]
        else:
            c2[e] = (costs[e][0] if bc2.get(e) is not None else costs[e][1]) + (2 if e in inval else 0)
    r2, h2, s2 = opt(sorted(rem), c2, 20)
    return {
        "draft": {"tainted_nodes": tn1, "tainted_shards": td1, "best_clean_snapshot": bc1, "stage1_recover": r1, "stage1_healthy_services": h1, "stage1_summary": s1},
        "revision": {"true_tainted_nodes": tn2, "true_tainted_shards": td2, "missed_taint": missed, "unnecessary_stage1": unnec, "invalidated_restores": inval, "stage2_recover": r2, "final_healthy_services": h2, "stage2_summary": s2},
    }


def test_independent_oracles_match_v4_graders(tmp_path):
    from test_challenge import transit as oracle_transit
    import audit_office_exec

    # 1. Two-turn tasks graded via delivery.json
    for tid, fn in [
        ("pipe-batch-budgetrev-4101", lambda ws, t: oracle_budgetrev(ws, t["revision_prompt"])),
        ("know-case-statute-4101", lambda ws, t: oracle_statute(ws, t["revision_prompt"])),
        ("long-evidence-recovery-4101", lambda ws, t: oracle_recovery(ws)),
    ]:
        td = TASKS / tid
        t = external_suite.load_task_dir(td)
        ans = fn(td / "workspace", t)
        rdir = tmp_path / tid
        handoff.write_answer(rdir, ans)
        g = grade.grade(str(td), str(rdir))
        assert g["pass"], (tid, g)
        # Negative: dropping draft fails
        bad_dir = tmp_path / (tid + "_bad")
        handoff.write_answer(bad_dir, {"draft": None, "revision": ans["revision"]})
        assert not grade.grade(str(td), str(bad_dir))["pass"]

    # 2. Single-turn JSON tasks
    for tid, fn in [
        ("know-case-origin-4101", oracle_origin),
        ("long-evidence-transit-4101", oracle_transit),
    ]:
        td = TASKS / tid
        ans = fn(td / "workspace")
        rdir = tmp_path / tid
        rdir.mkdir()
        (rdir / "result.json").write_text(json.dumps(ans), encoding="utf-8")
        g = grade.grade(str(td), str(rdir))
        assert g["pass"], (tid, g)

    # 3. Workbook staffing
    td_s = TASKS / "office-self-staffing-4101"
    w_s = tmp_path / "staffing"
    import shutil
    shutil.copytree(td_s / "workspace", w_s)
    audit_office_exec.s_staffing(w_s)
    assert grade.grade(str(td_s), str(w_s))["pass"]


def test_v4_seed_rotation(tmp_path):
    from io import BytesIO
    def run_gen(seed):
        dest = tmp_path / f"rot-{seed}"
        subprocess.run([sys.executable, "-B", str(ROOT / "tools/gen_v4_data.py"), "--seed", str(seed), "--out", str(dest)], check=True)
        assert not list(dest.glob("*/hidden"))
        return dest

    d1, d2 = run_gen(4101), run_gen(5202)
    ids1 = json.loads((d1 / "suite.json").read_bytes())["task_ids"]
    ids2 = json.loads((d2 / "suite.json").read_bytes())["task_ids"]
    assert len(ids1) == 6 and len(ids2) == 6
    # Shipped seed 4101 matches packed hidden answers exactly
    for tid in ids1:
        h_gen = answers.hidden_from_pack(str(d1), tid)
        h_ship = answers.hidden_from_pack(str(TASKS), tid)
        assert h_gen.keys() == h_ship.keys()
        for k in h_gen:
            if k.endswith(".xlsx"):
                wb1 = openpyxl.load_workbook(BytesIO(h_gen[k]))
                wb2 = openpyxl.load_workbook(BytesIO(h_ship[k]))
                assert {s.title: list(s.values) for s in wb1} == {s.title: list(s.values) for s in wb2}
            else:
                assert h_gen[k] == h_ship[k], (tid, k)
