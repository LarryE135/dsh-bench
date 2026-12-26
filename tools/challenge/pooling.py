"""Simultaneous clearing, exact allocation and monthly carry-forward of studio credits."""

from fractions import Fraction
from itertools import combinations

from .office import matrices, workbook


def settle(matrix, cash):
    """Start fully paid. Once an account falls short, it stays short.
    Every row leaks positive credit to Z, so the reduced systems are invertible.
    """
    n = len(matrix)
    short = []
    paid = [Fraction(1)] * n
    total = list(map(sum, matrix))
    while True:
        more = [
            i
            for i in range(n)
            if i not in short
            and cash[i] + sum(paid[j] * matrix[j][i] for j in range(n)) < total[i]
        ]
        if not more:
            return paid
        short.extend(more)
        mat = [
            [Fraction(total[i] if i == j else -matrix[j][i]) for j in short]
            + [
                Fraction(
                    cash[i] + sum(matrix[j][i] for j in range(n) if j not in short)
                )
            ]
            for i in short
        ]
        for k, row in enumerate(mat):
            pivot = row[k]
            row[:] = [v / pivot for v in row]
            for j, other in enumerate(mat):
                if j != k and other[k]:
                    other[:] = [v - other[k] * w for v, w in zip(other, row)]
        for i, row in zip(short, mat):
            paid[i] = row[-1]


def allocation(row, ratio):
    ideal = [x * ratio for x in row]
    base = list(map(int, ideal))
    order = sorted(range(len(row)), key=lambda i: (base[i] - ideal[i], i))
    for i in order[: int(sum(ideal)) - sum(base)]:
        base[i] += 1
    return base


def pooling(rng):
    sites = list("ABCDEFGH")
    cols = sites + ["Z"]
    idx = range(len(sites))
    inputs = [["期号", "组", "初始", "补贴包", *cols]]
    results = [["期组", "获选", "应付", "足额", "实付", "转下期", *cols]]
    schemes = [
        [
            "期号",
            "入选组",
            "足额组数",
            "外付分子",
            "外付分母",
            "使用补贴",
            "同优数",
            "实际外付",
        ]
    ]
    for region in range(4):
        carry = [[0] * 9 for _ in sites]
        for month in range(1, 4):
            code = f"Q{region + 1}-{month}"
            rows, cash, grant = [], [], []
            for i in idx:
                due = [0 if i == j else rng.randint(0, 25) for j in idx] + [
                    rng.randint(6, 35)
                ]
                budget, pack = rng.randint(3, 42), rng.choice([17, 23, 29, 35])
                if region == 0 and month == 1:
                    # A symmetric ring makes multiplicity and exact ties unavoidable.
                    due = [9 if (j - i) % 8 in (1, 2) else 0 for j in idx] + [12]
                    budget, pack = 6, 17
                inputs.append([code, sites[i], budget, pack, *due])
                rows.append([a + b for a, b in zip(due, carry[i])])
                cash.append(budget)
                grant.append(pack)
            options = {}
            for size in range(4):
                for chosen in combinations(idx, size):
                    cost = sum(grant[i] for i in chosen)
                    if cost <= 66:
                        ratio = settle(
                            rows,
                            [
                                x + (grant[i] if i in chosen else 0)
                                for i, x in enumerate(cash)
                            ],
                        )
                        ext = sum(p * r[-1] for p, r in zip(ratio, rows))
                        options[chosen] = ((ratio.count(1), ext, -cost), ratio)
            best = max(key for key, _ in options.values())
            ties = [c for c, (key, _) in options.items() if key == best]
            picked = min(ties)
            ext = best[1]
            external = 0
            for i, (row, fraction) in enumerate(zip(rows, options[picked][1])):
                actual = allocation(row, fraction)
                external += actual[-1]
                carry[i] = [x - y for x, y in zip(row, actual)]
                results.append(
                    [
                        code + sites[i],
                        int(i in picked),
                        sum(row),
                        int(fraction == 1),
                        sum(actual),
                        sum(carry[i]),
                        *actual,
                    ]
                )
            schemes.append(
                [
                    code,
                    "".join(sites[i] for i in picked) or "-",
                    best[0],
                    f"n{ext.numerator}",
                    f"d{ext.denominator}",
                    -best[2],
                    len(ties),
                    external,
                ]
            )
    body = inputs[1:]
    rng.shuffle(body)
    template, answer = matrices({"方案": schemes, "逐组": results})
    prompt = """替四个独立园区填好三个月的影棚积分清算工作簿。来源是 本期.xlsx，每行是一个组，A 至 H、Z 各列是该组本月新增应付给相应收款方的积分。期号如 Q2-3 指园区 2 第 3 月。逐组页的期组键在期号末尾直接加付款组字母。按两份内部通知处理，所有结果填成值，含数值零。"""
    files = {
        "input.xlsx": template,
        "本期.xlsx": workbook({"业务": [inputs[0], *body]}),
        "运营通知.txt": """各园区每月可给不超过三个不同组各发放其自己的整包补贴，所选包总额不超过 66，可空选。初始积分和补贴只供当月使用，剩余积分不滚存。另有上期逐笔未付余额累加到本期同一付款组、同一收款方的应付中，首月余额均为零。
当期同步清算，不能按行逐个结账。组 i 的资金 = 初始积分 + 获选时该组的补贴包 + 其他组本月向它的理论付款。实际入账的取整差额不反过来改变本月资金。其理论付款是把资金与该组应付总额中较小的那个数，按对各收款方的应付额比例分掉。Z 是园区外的收款方，不参加转付。无自付，每组对 Z 都有正应付。请解此联立关系，精确计算，不要迭代到约等于就截断。
挑方案时先最大化理论上足额清偿的组数（恰好清偿算足额），再最大化对 Z 的理论付款总和，再最小化使用的补贴总额。同优数按这三项完全相同的最优子集数计。最终取这些子集中按字母升序拼接的字符串字典序最小者，空串更小。只优化当期，该选择的未付余额带入下一月。
""",
        "入账通知.txt": """方案页入选组填升序拼接的组名字母，空选填 -。外付分子和外付分母为对 Z 的理论付款总和的最简分数，分别加小写 n 和 d 前缀按文本写入，如 n0、d1。实际外付填所有组实际付给 Z 的总和。
获选、足额两列按是 1 否 0 填。逐组页应付、实付、转下期三列都按组求和，末月也算转下期。A 至 H 和 Z 共九列填各笔实际付款。
每组单独取整。实付总额为该组理论付款总额向下取整。每笔先向下取整，至实付总额还有多少差额，就给小数余数最大的多少笔各加一。同余数按收款方字母升序在先者优先。实际付款与应付之间所欠的整数差额就是逐笔未付余额。
""",
    }
    return prompt, files, answer
