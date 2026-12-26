"""Four folios, shared review fees, and one-card counterfactuals."""

from itertools import permutations


NAMES = "梅兰竹菊松荷菱"
L = "ABCDEFG"


def between(x, y, z):
    return x < y < z or x > y > z


# Tuple arguments are positions of the seven plant motifs in reading order.
CARDS = [
    [
        (
            "翻到兰时，梅已经过去了，竹却还没见过。",
            lambda a, b, c, d, e, f, g: a < b < c,
        ),
        (
            "菊和荷中间夹的页数，比松与菱中间夹的恰少一页。",
            lambda a, b, c, d, e, f, g: abs(d - f) + 1 == abs(e - g),
        ),
        ("菱离卷首比梅离卷尾近。", lambda a, b, c, d, e, f, g: g < 8 - a),
        (
            "要说兰在前半本，得先有菊、竹相邻才行。",
            lambda a, b, c, d, e, f, g: b >= 4 or abs(c - d) == 1,
        ),
        (
            "从卷尾往回读，梅与松碰到的头一个是松，荷又比这两页都先遇到。",
            lambda a, b, c, d, e, f, g: f > e > a,
        ),
        (
            "兰、菊、荷里偏偏只有一个落在奇数页。",
            lambda a, b, c, d, e, f, g: b % 2 + d % 2 + f % 2 == 1,
        ),
        (
            "在竹之前的这几页里，梅与菱要么都在，要么都不在。",
            lambda a, b, c, d, e, f, g: (a < c) == (g < c),
        ),
        (
            "松与兰隔页相望，隔着的那一页不是荷。",
            lambda a, b, c, d, e, f, g: abs(e - b) == 2 and 2 * f != e + b,
        ),
        (
            "菱在荷的前一页，或菱在菊的后一页，也可能二者都有。",
            lambda a, b, c, d, e, f, g: g + 1 == f or d + 1 == g,
        ),
        (
            "前半本三页中，梅、兰、竹至多占一页。",
            lambda a, b, c, d, e, f, g: sum(x < 4 for x in (a, b, c)) <= 1,
        ),
        (
            "松同梅分居中页两侧，竹却和梅居同一侧。",
            lambda a, b, c, d, e, f, g: (e - 4) * (a - 4) < 0 and (c - 4) * (a - 4) > 0,
        ),
        (
            "顺着读到菊为止已经读了几页，倒着读到竹为止也是几页。",
            lambda a, b, c, d, e, f, g: d + c == 8,
        ),
    ],
    [
        ("先别管次序，兰和荷关于中页成镜像。", lambda a, b, c, d, e, f, g: b + f == 8),
        (
            "读完梅再翻两页就到竹，期间不会看到松。",
            lambda a, b, c, d, e, f, g: c == a + 2 and e != a + 1,
        ),
        (
            "荷前头的页数，至少是菊后头页数的两倍。",
            lambda a, b, c, d, e, f, g: f - 1 >= 2 * (7 - d),
        ),
        (
            "倒过来翻，菱在兰之前出现；顺着翻，菱又在梅之前出现。",
            lambda a, b, c, d, e, f, g: b < g < a,
        ),
        (
            "只要竹和菊之间夹的页数为偶数，兰就比松先读到。",
            lambda a, b, c, d, e, f, g: abs(c - d) % 2 == 0 or b < e,
        ),
        ("中页若不是梅，便是松。", lambda a, b, c, d, e, f, g: 4 in (a, e)),
        (
            "离荷最近的图案中有菱，离菱最近的图案中没有竹。",
            lambda a, b, c, d, e, f, g: abs(f - g) == 1 and abs(g - c) != 1,
        ),
        (
            "从梅、竹、菊中拿最靠后的那页出来，它与兰之间不夹别页。",
            lambda a, b, c, d, e, f, g: abs(max(a, c, d) - b) == 1,
        ),
        (
            "松与菊，一页在荷之前，一页在荷之后。",
            lambda a, b, c, d, e, f, g: between(e, f, d),
        ),
        (
            "书口朝我，按台面从左到右数，菱不在前三页。",
            lambda a, b, c, d, e, f, g: g <= 4,
        ),
        (
            "头两页恰含一张花页，尾两页一张花页都没有。",
            lambda a, b, c, d, e, f, g: (
                sum(x <= 2 for x in (a, b, d, f)) == 1 and max(a, b, d, f) <= 5
            ),
        ),
        (
            "说梅在兰之前、荷在菊之前、松在竹之前，三说不全对也不全错。",
            lambda a, b, c, d, e, f, g: 0 < sum((a < b, f < d, e < c)) < 3,
        ),
    ],
    [
        (
            "台面从右往左数，竹排在梅和松之间，紧不紧挨着无妨。",
            lambda a, b, c, d, e, f, g: between(a, c, e),
        ),
        (
            "兰的页号减去菱的页号，等于菊的页号减去松的页号。",
            lambda a, b, c, d, e, f, g: b - g == d - e,
        ),
        (
            "梅、荷、菱按阅读先后排好，恰好每隔一页见一张。",
            lambda a, b, c, d, e, f, g: (
                sorted((a, f, g)) == list(range(min(a, f, g), min(a, f, g) + 5, 2))
            ),
        ),
        (
            "从两端同时往中间翻，遇菊那一轮不会早于遇竹那一轮。",
            lambda a, b, c, d, e, f, g: abs(d - 4) <= abs(c - 4),
        ),
        (
            "只有当荷在卷尾，兰才与梅紧挨。",
            lambda a, b, c, d, e, f, g: f == 7 or abs(b - a) > 1,
        ),
        (
            "前三页中花页的数量比末三页多一。",
            lambda a, b, c, d, e, f, g: (
                sum((x < 4) - (x > 4) for x in (a, b, d, f)) == 1
            ),
        ),
        (
            "在松和菱这两页中，从卷首先遇上的那页跟竹的页号同奇偶。",
            lambda a, b, c, d, e, f, g: (min(e, g) - c) % 2 == 0,
        ),
        (
            "兰与荷之间夹着菊，但不夹竹。",
            lambda a, b, c, d, e, f, g: between(b, d, f) and not between(b, c, f),
        ),
        (
            "松不在两端，且它前后一页恰有一张花页。",
            lambda a, b, c, d, e, f, g: (
                1 < e < 7 and sum(abs(e - x) == 1 for x in (a, b, d, f)) == 1
            ),
        ),
        (
            "按台面从左向右，菊紧跟在菱之后，荷在这两者右边。",
            lambda a, b, c, d, e, f, g: d == g + 1 and f > d,
        ),
        (
            "从尾页往前数到兰为止，这一段内至少有三张花页。",
            lambda a, b, c, d, e, f, g: sum(x >= b for x in (a, b, d, f)) >= 3,
        ),
        (
            "梅不比竹靠近中页，菊则严格比竹靠近中页。",
            lambda a, b, c, d, e, f, g: abs(a - 4) >= abs(c - 4) > abs(d - 4),
        ),
    ],
    [
        ("梅既非卷首也非卷尾，而且离首更近。", lambda a, b, c, d, e, f, g: 1 < a < 4),
        (
            "若从左到右先看到荷后看到菊，那么顺读时竹应先于菱。",
            lambda a, b, c, d, e, f, g: f < d or c < g,
        ),
        (
            "荷在兰之前和竹在菊之前这两件事，恰有一件是真的。",
            lambda a, b, c, d, e, f, g: (f < b) != (c < d),
        ),
        (
            "松、竹、菱三页里最晚读到的，早于最后一张花页。",
            lambda a, b, c, d, e, f, g: max(e, c, g) < max(a, b, d, f),
        ),
        (
            "撇开所有花页再读，竹是第二张。",
            lambda a, b, c, d, e, f, g: between(e, c, g),
        ),
        (
            "从台面左端数梅排第几，从卷首数菊也排第几。",
            lambda a, b, c, d, e, f, g: a + d == 8,
        ),
        (
            "兰页过后恰余两张花页，且余下这两张相邻。",
            lambda a, b, c, d, e, f, g: (
                len([x for x in (a, d, f) if x > b]) == 2
                and max(a, d, f) - sorted((a, d, f))[1] == 1
            ),
        ),
        (
            "菱跟兰的间距不及菱跟荷的间距，页号差取绝对值。",
            lambda a, b, c, d, e, f, g: abs(g - b) < abs(g - f),
        ),
        (
            "按台面从右往左，遇竹后数第三张正是梅，遇竹当张不计。",
            lambda a, b, c, d, e, f, g: c + 3 == a,
        ),
        (
            "七页只看两端和正中，其中松、菊这两张至少能找着一张。",
            lambda a, b, c, d, e, f, g: bool({e, d} & {1, 4, 7}),
        ),
        (
            "菊到荷之间恰有一张花页，非花页夹了几张我说不准。",
            lambda a, b, c, d, e, f, g: between(d, a, f) != between(d, b, f),
        ),
        (
            "台面上松在兰左边，菱比它们都靠右，三者没有两页相邻。",
            lambda a, b, c, d, e, f, g: e > b + 1 and b > g + 1,
        ),
    ],
]
CHANGES = {
    "1-04": (
        "若菊、竹相邻，则兰在前半本。",
        lambda a, b, c, d, e, f, g: abs(c - d) != 1 or b < 4,
    ),
    "1-09": (
        "菊与荷恰在菱的左右两邻，谁在左无妨。",
        lambda a, b, c, d, e, f, g: abs(d - g) == abs(f - g) == 1,
    ),
    "2-02": (
        "竹的前一页是梅，梅之前紧挨着松。",
        lambda a, b, c, d, e, f, g: c == a + 1 == e + 2,
    ),
    "2-10": ("台面从右往左数，菱排在前三页之内。", lambda a, b, c, d, e, f, g: g <= 3),
    "3-07": (
        "松和菱中从卷尾先遇到的跟竹页号异奇偶。",
        lambda a, b, c, d, e, f, g: (max(e, g) - c) % 2 == 1,
    ),
    "3-12": (
        "菊离中页不比竹远，梅比两者都远。",
        lambda a, b, c, d, e, f, g: abs(a - 4) > abs(c - 4) >= abs(d - 4),
    ),
    "4-05": (
        "花页抽掉后，按台面从左向右，读到的第一张是竹。",
        lambda a, b, c, d, e, f, g: c > max(e, g),
    ),
    "4-11": (
        "菊与荷之间恰夹一张非花页，花页不限。",
        lambda a, b, c, d, e, f, g: sum(between(d, x, f) for x in (c, e, g)) == 1,
    ),
}


SCR = "白芮于纪连莫"
EXTRA = [6, 4, 5, 7, 3, 5]


def solve(deck, extra):
    # Allow exactly a specified set of writers to be unreliable.
    # An unused writer in a paid set can always be removed for a strictly lower loss.
    tables = []
    for key, rows in deck:
        seq = []
        for order in permutations(L):
            p = [order.index(key[k]) + 1 for k in range(7)]
            fails = [not pred(*p) for _, _, pred in rows]
            cost = sum(w for (m, w, _), f in zip(rows, fails) if f)
            mask = 0
            for (m, _, _), f in zip(rows, fails):
                if f:
                    mask |= 1 << m
            seq.append((mask, cost, "".join(order), fails))
        tables.append(seq)
    lo = 10**6
    margins = [[lo, lo] for _ in range(48)]
    for mask in range(64):
        permitted = [[r for r in table if not (r[0] & ~mask)] for table in tables]
        if not all(permitted):
            continue
        base = [min(r[1] for r in col) for col in permitted]
        score = sum(base) + sum(w for j, w in enumerate(extra) if mask >> j & 1)
        if score <= lo:
            tied = [[r[2] for r in col if r[1] == v] for col, v in zip(permitted, base)]
            n = 1
            for a in tied:
                n *= len(a)
            rep = "".join(map(min, tied))
            if score < lo:
                ways = 0
                best = rep
                lo = score
            ways += n
            best = min(best, rep)
        for j, col in enumerate(permitted):
            for _, c, _, fails in col:
                z = score + c - base[j]
                for k, failed in enumerate(fails):
                    row = margins[j * 12 + k]
                    row[failed] = min(row[failed], z)
    assert all(max(m) < 10**6 and min(m) == lo for m in margins)
    return {
        "loss": lo,
        "ways": ways,
        "order": [best[i : i + 7] for i in range(0, 28, 7)],
        "gaps": {
            f"{i // 12 + 1}-{i % 12 + 1:02}": [v - lo for v in row]
            for i, row in enumerate(margins)
        },
    }


def folio(rng):
    files = {}
    allnotes = []
    for j, cards in enumerate(CARDS, 1):
        key = "".join(rng.sample(L, 7))
        lines = [
            f"第{j}册。台面从{'左往右' if j % 2 else '右往左'}为顺读。",
            "本册临时页签  " + "  ".join(k + "为" + n for k, n in zip(key, NAMES)),
        ]
        group = []
        authors = list(range(6)) * 2
        rng.shuffle(authors)
        for idx, ((note, pred), m) in enumerate(zip(cards, authors), 1):
            code = f"{j}-{idx:02}"
            w = rng.choice([1, 1, 2, 2, 3])
            lines.append(f"{code}  {SCR[m]}  {w}  {note}")
            group.append((m, w, pred))
        files[f"散页/第{j}册.txt"] = "\n".join(lines) + "\n"
        allnotes.append((key, group))
    extra = EXTRA[:]
    prompt = """整理四册散页图谱。每册的七张实页各用页签 A 到 G 中的一个标记，读序未知。每册的台面方向、页签和图案对应关系都可靠，各册分别见散页目录。请用馆内核算方法恢复全套最可信读序。把初稿写到 draft.json，后面还有一轮整理，保留你的计算文件，方便接续。"""
    files[
        "整理细则.md"
    ] = """每册顺读是从卷首到卷尾，页号从 1 到 7，不看页签字母的大小。说到台面左右一律用各册指明的方向，其他前后、倒读等按读序。前半本是 1—3 页，末三页是 5—7 页。中页是第 4 页，首尾各是一页。每翻一页前进一步。梅兰菊荷算花页，其余算非花页。卡片里的“若”“只要”“只有”均作通常逻辑条件，不附带存在或逆向推论。
每条卡片是对该册的一个完整断言，列依次为卡号、抄手、权重、正文。同一张卡上若有多个并列要求，须全部满足。允许卡片之间冲突。对四册读序一起算损失。每张假卡片损失其权重，此外每位抄手只要出过假卡片，再对全套一次加收其复查费。白6、芮4、于5、纪7、连3、莫5。同一抄手跨册收费也只收一次。
提交一个 JSON 对象，数字都用整数。
loss 为最低总损失，ways 为达到它的不同四册读序组合的精确个数。order 是四个读序字符串组成的数组，依册号从小到大，每串按顺读列七个页签，取四串相连后按 A 到 G 字典序最小的整套最优读序。
gaps 为以全部卡号为键的对象，值是二元整数数组 [强制该卡为真时最低总损失减 loss, 强制该卡为假时最低总损失减 loss]。每次只加这一项限制，重新优化整套，卡片照常计费。两项都能实现，也可能两项均为零。
只用上述字段。"""
    draft = solve(allnotes, extra)
    update = """现在按新到的勘误单另写 result.json。不要改动 draft.json 及原始材料。沿用整理细则和原有散页，将以下八行替换到相应卡片的正文中，各行都是整条替换。\n"""
    for code, (text, pred) in CHANGES.items():
        update += code + "  " + text + "\n"
        j, i = map(int, code.split("-"))
        m, w, _ = allnotes[j - 1][1][i - 1]
        allnotes[j - 1][1][i - 1] = (m, w, pred)
    update += """另把第二、四册中署名于的卡片改归莫，原署名莫的仍归莫。所有册的复查费中，白与连对调。原来权重为 1 的卡片，凡改归莫（本次从于改为莫）的改为 3。其余不变。
按新条件交付 loss、ways、order、gaps，另附 moved 字段。它是卡号按字典序升序组成的数组，仅收录在所有最优读序中真假状态类别发生改变的卡。按相同卡号比较勘误前后的正确结论，类别为恒真、恒假或两者都有。不要加入其他字段。"""
    for j in (1, 3):
        group = allnotes[j][1]
        for i, (m, w, pred) in enumerate(group):
            if m == 2:
                group[i] = (5, 3 if w == 1 else w, pred)
    extra[0], extra[4] = extra[4], extra[0]
    final = solve(allnotes, extra)
    final["moved"] = [
        k
        for k, v in draft["gaps"].items()
        if list(map(bool, v)) != list(map(bool, final["gaps"][k]))
    ]
    return prompt, update, files, {"draft": draft, "revision": final}
