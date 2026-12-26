"""Conditional commitments under simultaneous votes and binding amendments."""

from itertools import combinations, product

from . import table

NAMES = "甲乙丙丁戊己庚辛壬癸子丑寅卯"
SEATS = "ABCDEFGHIJKLMN"
NOTES = [
    "除非甲和己中恰有一人投白，我不会投白。",
    "丙、辛、寅三人只要不是全投同色，我就跟乙同色。",
    "戊比照丁投票、壬不比照癸投票，这两件里有且仅有一件成立时我投黑，其他时候投白。",
    "要让我跟丑投同色，至少得让庚和卯有一个投白。",
    "把子、戊、癸的票按此序排开。我跟排在第一张黑票之前的那张同色。若第一张就是黑票或根本没有黑票，我改跟辛投相反色。",
    "甲乙各执一色时我服从寅，否则我反着丙的意思投。",
    "丁不肯投白就罢了。只要他肯投白，我和己就不能一起投黑。",
    "子丑寅卯四票黑多我投黑，白多我投白，平分时只要戊和庚不同色我就投白，平分且他俩同色时我投黑。",
    "若壬跟着辛投，我投什么都行。若没跟，我只在甲、乙、癸的白票数为偶数时才会投白。",
    "在丙、丁、戊、己中，白票不满两张时我随庚，恰两张时我随甲，其余情况我不随庚。",
    "我的票和卯相同，当且仅当乙和丑的票不同。",
    "除甲、卯均投黑的情形外，我、寅、子三人不能都投同色。",
    "若我不随癸，辛和丁就须一个随我一个随癸。这是我唯一的承诺。",
    "‘庚投白就有戊投白’与‘子投黑就有乙投黑’两句话至少一句不成立时我投白，否则投黑。",
]
AMEND = {
    1: "甲和己恰有一个投白就足以让我投白。",
    4: "只要庚与卯不全投黑，我就随丑。",
    7: "只要我和己没有一起投黑，丁就须投白。",
    9: "若壬没有跟着辛投，我就投黑。若跟着投，则甲、乙、癸白票数为偶数是我投白的充要条件。",
    12: "甲和卯全投黑时我和寅、子中恰好一人同色，其他情况下我不受约束。",
    14: "‘庚投白就有戊投白’与‘子投黑就有乙投黑’有且仅有一句成立时我投白，否则投黑。",
}


def violations(paper, slate, amended):
    a, b, c, d, e, f, g, h, i, j, k, l, m, n = slate
    x, b2, c2, d2, e2, f2, g2, h2, i2, j2, k2, l2, m2, n2 = [slate[u] for u in paper]
    left = not g or e
    right = k or not b
    size = c + d + e + f
    tail = k + l + m + n
    rules = [
        not x or a != f,
        c == h == m or b2 == b,
        c2 == ((e == d) == (i != j)),
        d2 != l or g or n,
        e2 == (1 if k and not (e and j) else 1 - h),
        f2 == (m if a != b else 1 - c),
        not d or g2 or f,
        h2 == (tail > 2 or (tail == 2 and e != g)),
        i == h or not i2 or (a + b + j) % 2 == 0,
        j2 == (g if size < 2 else a if size == 2 else 1 - g),
        (k2 == n) == (b != l),
        not (a or n) or not (l2 == m == k),
        m2 == j or h != d,
        n2 == (not (left and right)),
    ]
    if amended:
        rules[0] = a == f or x
        rules[3] = not (g or n) or d2 == l
        rules[6] = not (g2 or f) or d
        rules[8] = i2 == (i == h and (a + b + j) % 2 == 0)
        rules[11] = a or n or m != k
        rules[13] = n2 == (left != right)
    return sum(1 << author for author, ok in zip(paper, rules) if not ok)


def decide(paper, costs, amended):
    # Accumulate all overrides compatible with each vote. A vote only
    # requires overriding those signatories whose original letter it violates.
    panels = {}
    for size in range(4):
        for who in combinations(range(14), size):
            for choices in product((0, 1), repeat=size):
                key = (
                    sum(1 << u for u in who),
                    sum(v << u for u, v in zip(who, choices)),
                )
                fee = sum(costs[u][v] for u, v in zip(who, choices))
                tag = "".join(SEATS[u] + str(v) for u, v in zip(who, choices)) or "-"
                panels[key] = [tag, fee, 0, 0]
    for slate in product((0, 1), repeat=14):
        wrong = violations(paper, slate, amended)
        room = 3 - bin(wrong).count("1")
        if room < 0:
            continue
        vote = sum(v << u for u, v in enumerate(slate))
        left, right = sum(slate[:7]), sum(slate[7:])
        passes = (left >= 4 and right >= 4) or (
            left + right >= 9 and slate[0] and slate[13]
        )
        eligible = [u for u in range(14) if not (wrong >> u & 1)]
        for extra in range(room + 1):
            for more in combinations(eligible, extra):
                force = wrong + sum(1 << u for u in more)
                row = panels[force, vote & force]
                row[2] += 1
                row[3] += passes
    states = {}
    win = {}
    for tag, fee, total, yes in panels.values():
        kind = 0 if not total else 1 if not yes else 2 if yes < total else 3
        states[tag] = kind
        if kind == 3:
            win[tag] = (fee, -total)
    best = min(win.values(), default=(-1, 0))
    return dict(
        free=panels[0, 0][2:],
        counts=[list(states.values()).count(k) for k in range(4)],
        fee=best[0],
        support=-best[1],
        plans=sorted(tag for tag, value in win.items() if value == best),
    ), states


def conclave(rng):
    files = {}
    draft = {}
    revision = {}
    rows = []
    for idx in range(1, 7):
        ident = f"P{idx}"
        paper = rng.sample(range(14), 14)
        costs = [(rng.randint(1, 4), rng.randint(1, 4)) for _ in SEATS]
        for note, u in enumerate(paper, 1):
            rows.append([ident, note, NAMES[u], SEATS[u], *costs[u]])
        draft[ident], prev = decide(paper, costs, False)
        revision[ident], now = decide(paper, costs, True)
        move = [[0] * 4 for _ in range(4)]
        for tag, a in prev.items():
            move[a][now[tag]] += 1
        revision[ident]["flow"] = move
    rng.shuffle(rows)
    files["签署.csv"] = table("议案 信号 签署人 席位 定黑费 定白费", rows)
    files[
        "约定.txt"
    ] = """每案十四人，一人一席，各签一封信。签署表的信号即信的序号，每案各信对应的签署人见表，姓名对应的席位跨案不变。正文的我指本案该信的签署人，其余人名总指姓名本人，包括恰好指回本人时。‘随’‘跟着’‘比照’都仅表示票色相同。每人同时且必须投黑白之一。只有满足每一封仍有约束力的信和所有定票指令的整套十四票才是可行票局。
信的约定按二值逻辑理解。只要、若表示充分条件，只有、才表示必要条件，除非 A 否则 B 表示 A 不成立时必须 B。没有写出的逆命题不强加。比如‘甲不投黑我便投黑’允许甲投黑而我也投黑，甲投白而我也投白就不行。各信只限制本案中的票色组合，不表示投票先后。循环和自指一律按同时满足来处理。
A 到 G 为前厅，H 到 N 为后厅。两厅各至少四白就通过。另有特许通道，合计至少九白且 A、N 都投白也通过。两条任一满足即通过，否则否决。
每案考虑所有给零至三位不同成员定票的方案。每个被定票的人指明一种颜色，该人原信完全解除，原信里对他人的要求也一起取消。其他信提到此人的地方仍照常用其实际票色。费用为签署表中被定票人相应定黑费或定白费的总和。无论是否恰好会自发投此色都收费。
"""
    for i, note in enumerate(NOTES, 1):
        files[f"信函/{i:02}.txt"] = f"第{i}号信\n{note}\n"
    prompt = """请为六项议案核算定票预案。看约定.txt、签署.csv 和十四封信。先写 draft.json，保留计算文件供后续修改。结果是以 P1 至 P6 为键的对象，每案一个对象，字段如下。
free 为 [无人定票时可行票局数,其中通过票局数]。不同席位投色串各算一局。
counts 依次列全体定票方案中四类各有几个，0 类无可行票局，1 类有可行票局但全否决，2 类通过否决都有，3 类有可行票局且全通过。无人定票也算一个方案。
只在 3 类中先取费用最低、再取可行票局数最多。fee 填其费用，support 填其可行票局数，plans 是所有并列最优的方案编码按字典序升序的数组。每个方案按席位升序拼接席位字母和票色数字，黑为 0 白为 1，例如 A1N0。无人定票记为 -。若无 3 类，则 fee 填 -1、support 填 0、plans 为空数组。数字用整数，counts 用四个整数的数组，不加其他字段。"""
    rev = """现在六案同时收到修订。以下按信号整封替换正文，签署人不变，其他规则一概不变。\n"""
    rev += "\n".join(f"第{i}号信  {s}" for i, s in AMEND.items())
    rev += "\n保留 draft.json 原样。按新信另交 result.json，各议案仍写 free、counts、fee、support、plans，再增 flow 字段。flow 为四行四列的整数二维数组，以 0、1、2、3 类为序，行是原信下的正确类别，列是修订后类别，格中为相应定票方案数。逐个按同一个方案比较，未变类也要计入。不要加其他字段。"
    return prompt, rev, files, dict(draft=draft, revision=revision)
