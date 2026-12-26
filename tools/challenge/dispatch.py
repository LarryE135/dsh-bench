"""Five-round staffing. Enumerate Latin schedules subject to blocked visits."""
from itertools import permutations
from random import Random

from .office import matrices, workbook
from . import shards

TEAM = "ABCDE"


def staffing(rng):
    jobs = [f"H{i:02}" for i in range(9)]
    # Cost and closures refer to the same 125 possible visits in each district.
    rates = []
    blocks = []
    routes = [["片区"] + [f"{r}{s}" for r in range(1, 6) for s in TEAM]]
    revised = [routes[0][:]]
    audit = [["片区", "原峰值", "原合计", "原方案数", "改动格", "新峰值", "新合计", "新方案数", "固定格"]]
    for job in jobs:
        cost = {}
        for r in range(5):
            for i, member in enumerate(TEAM):
                for place in range(5):
                    price = rng.randrange(1, 12) if job not in ("H00", "H01") else 4
                    cost[r, i, place] = price
                    rates.append([job, r + 1, member, place + 1, price])
        # Keep one cyclic square feasible at opening, but do not privilege it when ranking.
        draw = Random("4101/office-self-staffing") if job == "H00" else rng
        banned = set(draw.sample([k for k in cost if (k[0]+k[1]) % 5 != k[2]], 13))
        for r, i, loc in sorted(banned):
            blocks.append([job, 1, r+1, TEAM[i], loc+1])

        def optimize(old):
            choices = [[p for p in permutations(range(5))
                        if all((r, i, x) not in banned for i, x in enumerate(p))
                        and (not old or r or p == old[0])] for r in range(5)]
            best = route = None
            count = 0
            fixed = set()

            def search(r, rows, seen, price, changes):
                nonlocal best, count, route, fixed
                if old and best and changes > best[0]:
                    return
                if r == 5:
                    rank = (changes, max(price), sum(price))
                    if best is None or rank < best:
                        best, count, route = rank, 1, rows
                        fixed = {(j, k) for j in range(5) for k in range(5)}
                    elif best == rank:
                        count += 1
                        fixed = {(j, k) for j, k in fixed if route[j][k] == rows[j][k]}
                    return
                for p in choices[r]:
                    if any(seen[i] & (1 << x) for i, x in enumerate(p)):
                        continue
                    bill = [price[i] + cost[r, i, x] + (2 * abs(x-rows[-1][i]) if r else 0)
                            for i,x in enumerate(p)]
                    search(r+1, rows+[p], [seen[i] | 1 << x for i,x in enumerate(p)], bill,
                           changes + (sum(a != b for a,b in zip(p, old[r])) if old else 0))

            search(0, [], [0]*5, [0]*5, 0)
            return route, best, count, len(fixed)

        first, rank, count, _ = optimize(None)
        # Any full permutation of the last four rows preserves round one.
        alternate = [first[0], *first[2:], first[1]]
        for r in range(1, 5):
            for i in range(5):
                if (r, i, alternate[r][i]) in banned:
                    blocks.append([job, 2, r+1, TEAM[i], alternate[r][i]+1])
                    banned.remove((r,i,alternate[r][i]))
        changes = [(1, 0), (2, 1)] if job == "H00" else rng.sample([(r,i) for r in range(1,5) for i in range(5)], 5)
        for r,i in changes:
            blocks.append([job, 2, r+1, TEAM[i], first[r][i]+1])
            banned.add((r,i,first[r][i]))
        second, score, n, fixed = optimize(first)
        assert second and score[0] >= 5
        routes.append([job]+[x+1 for p in first for x in p])
        revised.append([job]+[x+1 for p in second for x in p])
        audit.append([job, *rank[1:], count, *score, n, fixed])

    blank, answer = matrices({"开班":routes, "改派":revised, "核算":audit})
    rng.shuffle(rates)
    sheets = {f"单价{i}":[["区","轮","组","站","单价"],*rates[i::3]] for i in range(3)}
    ws = {"input.xlsx":blank, "visits.xlsx":workbook(sheets)}
    ws.update(shards(rng, "changes", "area wave turn team stop", blocks, 5))
    ws["rules.md"] = """# 巡检排班
各区独立，5 轮，每组每轮去一个站。各轮 5 组必须覆盖 1 至 5 号站各一次。每组跨 5 轮也必须把每站各去一次。
visits.xlsx 的全部分片给出到访单价。每组费用为五次到访单价之和，再加每次相邻轮之间站号差的绝对值乘 2。没有出发或返程费用。峰值为五组各自总费用的最大值，合计为五组总费用之和。
初始均可到访。changes 分片每行将给定区、轮、组、站的许可翻转一次。开班仅应用 wave 1，改派在此基础上再应用 wave 2。各波内无重复。两次都保证有解。
"""
    ws["tie.md"] = """开班先最小化峰值，再最小化合计。改派锁定已执行的开班第一轮，先最小化 25 格中与开班选定表不同的格数，再最小化新峰值、再最小化新合计。
两次均先按上述数值目标统计全部并列最优表数量，再从中取按轮次 1 至 5、同轮按组 A 至 E 展开的站号串字典序最小者填表。表头 2C 指第二轮 C 组。固定格是所有并列最优改派表都填相同站号的位置总数，包括锁定轮。全部填整数。"""
    return "按 rules.md 和 tie.md，用外部单价及两波变动完成开班和改派，在核算页同时填写数值目标、并列方案数和固定格数。", ws, answer
