"""Scenario-tree scheduling with a common guaranteed floor and recourse costs."""

from itertools import permutations, product

from .office import matrices, workbook

TITLES = "ABCDEFG"
LEAVES = ("LX", "LY", "RX", "RY")
NODES = ("S", "L", "R", *LEAVES)
SLOTS = [
    (node, i)
    for node in NODES
    for i in (
        range(2) if node == "S" else range(2, 4) if len(node) == 1 else range(4, 7)
    )
]


def returns(gross, costs, contracts):
    scores = {leaf: {} for leaf in LEAVES}
    for p in permutations(TITLES):
        key = "".join(p)
        for leaf in LEAVES:
            nodes = ("S", "S", leaf[0], leaf[0], leaf, leaf, leaf)
            value = sum(gross[nodes[i], i][c] for i, c in enumerate(p))
            value -= sum(costs[x][y] for x, y in zip(p, p[1:]))
            a, b, c, d, e, f, g = contracts[leaf]
            ia, ib, ic, id_, ie, iff, ig = map(p.index, (a, b, c, d, e, f, g))
            if ia < ib and abs(ib - ic) != 1:
                value -= 3
            if (id_ < 2) != (ie >= 4) and iff < ig:
                value += 4
            if (ia < ic < ie or ie < ic < ia) and (ib + ig) % 2 == 0:
                value += 2
            if ia > 3 and id_ > 3 and abs(ia - id_) == 1:
                value -= 5
            scores[leaf][key] = value
    return scores


def plan(scores, weights, ban=None):
    # For any fixed four-night prefix, each leaf can independently maximize
    # revenue. A positive weight makes every optimum do so.
    parts = {}
    for leaf in LEAVES:
        table = {}
        for path, value in scores[leaf].items():
            if ban:
                node, i, title = ban
                if (node == "S" or leaf.startswith(node)) and path[i] == title:
                    continue
            pre = path[:4]
            if pre not in table or value > table[pre][0]:
                table[pre] = (value, 1, path[4:])
            elif value == table[pre][0]:
                old = table[pre]
                table[pre] = (value, old[1] + 1, min(old[2], path[4:]))
        parts[leaf] = table
    # Enumerate both middle decisions jointly. A branch need not maximize
    # its own minimum once another branch limits the global guarantee.
    best = None
    for start in permutations(TITLES, 2):
        prefix = "".join(start)
        branches = []
        for side in "LR":
            pairs = []
            u, v = side + "X", side + "Y"
            for mid in permutations(sorted(set(TITLES) - set(start)), 2):
                ab = "".join(mid)
                k = prefix + ab
                if k not in parts[u] or k not in parts[v]:
                    continue
                a, b = parts[u][k], parts[v][k]
                pairs.append(
                    (
                        min(a[0], b[0]),
                        a[0] * weights[u] + b[0] * weights[v],
                        a[1] * b[1],
                        ab,
                        a[2] + b[2],
                        (a[0], b[0]),
                    )
                )
            branches.append(pairs)
        for l, r in product(*branches):
            key = (min(l[0], r[0]), l[1] + r[1])
            if best is None or key >= best:
                seq = prefix + l[3] + r[3] + l[4] + r[4]
                if key != best:
                    count = 0
                    first = seq
                    pay = l[5] + r[5]
                    best = key
                count += l[2] * r[2]
                if seq < first:
                    first = seq
                    pay = l[5] + r[5]
    return (*best, count, first, *pay)


def repertory(rng):
    prices = [["团", "节点", "夜", *TITLES]]
    swaps = [["团", "前剧", *TITLES]]
    letters = [["团", "情形", "份数", "甲", "乙", "丙", "丁", "戊", "己", "庚"]]
    schemes = [["团", "保底", "加权", "同优数", "排单", *LEAVES]]
    alternatives = [
        ["团-节点-夜", "原剧", "新保底", "新加权", "新同优数", "新排单", "变动格数"]
    ]
    for index in range(9):
        name = f"T{index + 1:02}"
        scale = index % 3 + 1
        gross = {}
        for n, i in SLOTS:
            row = [
                10 if index == 0 else rng.randint(8 - scale, 8 + scale) for c in TITLES
            ]
            gross[n, i] = dict(zip(TITLES, row))
            prices.append([name, n, i + 1, *row])
        costs = {}
        for x in TITLES:
            row = [0 if x == y or not index else rng.randint(0, scale) for y in TITLES]
            costs[x] = dict(zip(TITLES, row))
            swaps.append([name, x, *row])
        contracts = {}
        weights = {}
        for leaf in LEAVES:
            contracts[leaf] = rng.sample(TITLES, 7) if index else list(TITLES)
            weights[leaf] = rng.randint(1, 5)
            letters.append([name, leaf, weights[leaf], *contracts[leaf]])
        scores = returns(gross, costs, contracts)
        chosen = plan(scores, weights)
        schemes.append([name, *chosen])
        for (node, i), title in zip(SLOTS, chosen[3]):
            other = plan(scores, weights, (node, i, title))
            changes = sum(a != b for a, b in zip(chosen[3], other[3]))
            alternatives.append([f"{name}-{node}-{i + 1}", title, *other[:4], changes])
    for table in (prices, swaps, letters):
        table[1:] = rng.sample(table[1:], len(table) - 1)
    template, answer = matrices({"排期": schemes, "换剧": alternatives})
    prompt = """给九个巡演团各排一周剧目，兼做临时换剧预案。取数自 档期.xlsx，按 巡演说明.txt 与 赞助信.txt 核算。每个团单独优化。把结果作为值写进模板的排期和换剧两页。"""
    files = {
        "input.xlsx": template,
        "档期.xlsx": workbook({"票房": prices, "换景费": swaps, "赞助": letters}),
        "巡演说明.txt": """每团连演七夜，剧目 A 至 G 在任一实际发生的七夜里各演一次。订排单时要列出四种情形下的全部预案，未知的消息不能提前用。
头两夜未收到消息，节点 S。第三夜开始前得知 L 或 R，第三、四夜只看这一条消息。第五夜开始前再得知 X 或 Y，末三夜使用完整情形 LX、LY、RX 或 RY。相同节点同一夜只能有一个决定。例如 LX 和 LY 的头四夜逐夜相同。各节点的决定按 S、L、R、LX、LY、RX、RY 顺序，每个节点内按夜从早到晚，串成十八个大写字母的排单。两个排单任意一格不同就分别计数。
每种情形的净额是七夜票房之和减去六次换景费，再按赞助信结算。票房按实际节点和夜号查。换景费看前一夜的剧所在行、后一夜的剧所在列，跨消息日照收。赞助表的份数只在比较加权额时使用。
保底是四种情形净额的最小值。加权是各情形净额乘其份数之和，不除以总份数。先让整份排单的保底最高，继而让整份排单的加权最高，不再逐分支另挑保底。同优数填同时达到这两项目标的排单总数。排单取其中按 A 到 G 字典序最小的一个。排期页最后四列填这份排单各情形的净额。
换剧页的每一行是独立预案。原剧按排期页选定的排单取。仅禁止在这一节点这一夜上演原剧，重新从头优化全团排单，包括较早的夜晚。新列规则与排期相同。变动格数按两串十八个字母逐位对比。所有数均填整数。
""",
        "赞助信.txt": """各团各情形以赞助表中对应行给出的甲至庚代号为准，甲等代号各代表一部剧。只看这一情形实际演的七夜。以下四条可叠加，各自至多结算一次。
一、甲先于乙上演时，只有把丙安排在紧挨乙的那晚（前后均可），才能免掉三点扣款。甲晚于乙就不扣这笔。
二、丁在头两夜、戊在末三夜这两件事有且仅有一件办到，且从散场往前回看先见庚后见己的，奖四点。
三、丙排在甲和戊之间（甲戊谁先均可），同时乙和庚上演的夜号同奇偶，奖两点。
四、甲和丁若在末三夜接连上演，扣五点，不论谁先。两剧须都在末三夜。
""",
    }
    return prompt, files, answer
