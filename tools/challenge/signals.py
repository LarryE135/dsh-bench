"""A finite information model. Interpret the prose against full histories, not the true row alone."""

from collections import defaultdict

from . import table

# Formulas here are only for data generation. Each observer sees a partition of the active rows.
# & | ! are classical connectives. K,P,U,T are knowledge, possibility, ignorance and knows-whether.
# D uses pooled information. C uses reflexive-transitive closure of the union.
REPORTS = [
    ("甲能确定红灯到底亮没亮。", "TA r"),
    ("乙并不知道蓝灯亮着。", "! KB b"),
    ("丙不能确定绿灯的亮灭。", "UC g"),
    ("丁看来，红蓝两灯恰亮一盏是有可能的。", "PD ^ r b"),
    ("甲知道，乙无法判定蓝灯的亮灭。", "KA UB b"),
    ("乙还不能断言甲知道红灯亮着。", "! KB KA r"),
    ("丙觉得甲有可能知道绿灯没亮。", "PC KA ! g"),
    (
        "甲不能排除这种情况，丁既不知道红灯亮着，也不知道蓝灯没亮。",
        "PA & ! KD r ! KD ! b",
    ),
    ("丁知道甲、乙当中至少一人能确定绿灯的亮灭。", "KD | TA g TB g"),
    (
        "丙知道的是‘红灯亮或者蓝灯亮’，但两盏灯里面，哪一盏亮着他都无法断言。",
        "& KC | r b & ! KC r ! KC b",
    ),
    ("假如乙知道红灯没亮，那么甲就能判定蓝灯的亮灭。", "| ! KB ! r TA b"),
    ("甲知道下述蕴涵成立，若绿灯亮，则丁无法确定红灯的亮灭。", "KA | ! g UD r"),
    (
        "合看甲、乙的全部信息，可以确定红灯亮着，而甲乙各自单看都不能确定红灯亮着。",
        "& DAB r & ! KA r ! KB r",
    ),
    ("丙能确定‘丁知道蓝灯亮着’这句话的真假。", "TC KD b"),
    ("丁无法判定甲是否能确定绿灯的亮灭。", "UD TA g"),
    ("甲乙之间，‘绿灯亮或者红灯没有亮’已是共同知识。", "CAB | g ! r"),
    ("乙和丙都知道红灯亮着，但在这两人之间还不是共同知识。", "& & KB r KC r ! CBC r"),
    ("乙丙之间有这样一条共同知识，甲不能排除蓝灯亮的可能。", "CBC PA b"),
    ("合看丙、丁的信息能断言，甲知道红灯亮着或者乙知道绿灯亮着。", "DCD | KA r KB g"),
    ("甲能判定‘丙丁之间把蓝灯不亮当作共同知识’这件事是否成立。", "TA CCD ! b"),
    (
        "在乙看来的某种可能情形下，丙可以判定红灯亮灭，丁却连蓝灯是否亮着也判不出。",
        "PB & TC r UD b",
    ),
    ("红蓝两灯状态相同，却没有成为甲丁之间的共同知识。", "& ! ^ r b ! CAD ! ^ r b"),
    (
        "丙认为甲可能确定蓝灯亮着，且丙也认为甲可能确定蓝灯没亮。两种可能可以发生在不同情形。",
        "& PC KA b PC KA ! b",
    ),
    (
        "乙知道‘甲能确定红灯亮灭’与‘丁能确定绿灯亮灭’这两件事恰有一件成立。",
        "KB ^ TA r TD g",
    ),
    ("甲知道乙无法确定‘丙知道红灯亮着’的真假。", "KA UB KC r"),
    ("丁知道甲乙二人合看全部信息也推不出绿灯亮着。", "KD ! DAB g"),
    ("合看甲丙的信息，能断定乙还没有把握说‘丁能判定蓝灯亮灭’。", "DAC ! KB TD b"),
    ("甲乙之间的共同知识中有这一条，丙能判定丁是否知道红灯没亮。", "CAB TC KD ! r"),
    ("乙不能确定，‘甲知道绿灯亮’和‘丙知道蓝灯亮’是否同真同假。", "UB ! ^ KA g KC b"),
    (
        "甲丁之间有这样一条共同知识，乙与丙合看信息就能断言红灯与蓝灯中至少有一盏没亮。",
        "CAD DBC ! & r b",
    ),
]

STEPS = [
    # Discard rows contradicting the public message. Simultaneous private updates use the old model.
    (2, True, [(1, 4), (8, 2), (3, 8), (7, 3)]),
    (6, True, [(13, 4), (14, 12), (9, 17), (5, 11)]),
    (22, True, [(29, 24), (21, 25), (16, 27), (15, 26)]),
]


def evaluate(facts, obs):
    active = set(obs)
    buckets = {}

    def partition(code):
        if code in buckets:
            return buckets[code]
        op, names = code[0], code[1:]
        groups = defaultdict(set)
        for i in active:
            groups[tuple(obs[i][a] for a in names)].add(i)
        if op == "C":
            # Flood the graph of pairwise indistinguishability.
            groups.clear()
            adj = defaultdict(set)
            for name in names:
                for cell in partition("K" + name):
                    for i in cell:
                        adj[i].update(cell)
            unseen = set(active)
            while unseen:
                v = unseen.pop()
                groups[v].add(v)
                todo = [v]
                while todo:
                    more = adj[todo.pop()] & unseen
                    unseen -= more
                    groups[v].update(more)
                    todo.extend(more)
        buckets[code] = list(groups.values())
        return buckets[code]

    def parse(tokens):
        word = next(tokens)
        if word in facts:
            return facts[word] & active
        x = parse(tokens)
        if word == "!":
            return active - x
        if word == "&":
            return x & parse(tokens)
        if word == "|":
            return x | parse(tokens)
        if word == "^":
            return x ^ parse(tokens)
        hit = set()
        for cell in partition(word):
            test = {
                "P": bool(cell & x),
                "T": cell <= x or not cell & x,
                "U": bool(cell - x) and bool(cell & x),
            }.get(word[0], cell <= x)
            if test:
                hit.update(cell)
        return hit

    result = {}
    for n, (_, formula) in enumerate(REPORTS, 1):
        tokens = iter(formula.split())
        result[n] = parse(tokens)
        assert not list(tokens)
    return result


def signals(rng):
    facts = {x: set() for x in "rbg"}
    obs = {}
    rows = []
    for i in range(576):
        rid = f"J{i + 1:03}"
        colors = [rng.randrange(2) for _ in facts]
        for f, on in zip(facts, colors):
            if on:
                facts[f].add(rid)
        obs[rid] = {a: (i // 24, rng.randrange(10)) for a in "ABCD"}
        rows.append([rid, *colors, *(f"{t:02}-{v}" for t, v in obs[rid].values())])
    rng.shuffle(rows)
    files = {"场景表.csv": table("编号 红 蓝 绿 甲 乙 丙 丁", rows)}
    files["访谈命题.txt"] = (
        "\n".join(f"{i:02} {t}" for i, (t, _) in enumerate(REPORTS, 1)) + "\n"
    )
    files["通知记录.txt"] = (
        "\n".join(
            f"第{i}轮 公开 {p:02} 为{'真' if yes else '假'}。私发 "
            + "，".join(
                f"{a}收{v:02}和{w:02}" for a, (v, w) in zip("甲乙丙丁", messages)
            )
            + "。"
            for i, (p, yes, messages) in enumerate(STEPS, 1)
        )
        + "\n"
    )
    out = {}
    for t in range(len(STEPS) + 1):
        truth = evaluate(facts, obs)
        out[f"T{t}"] = {
            rid: [n for n, valid in truth.items() if rid in valid]
            for rid in sorted(obs)
        }
        if t == len(STEPS):
            break
        p, yes, messages = STEPS[t]
        obs = {
            rid: {
                a: (*history, rid in truth[v], rid in truth[w])
                for (a, history), (v, w) in zip(view.items(), messages)
            }
            for rid, view in obs.items()
            if (rid in truth[p]) == yes
        }
    prompt = """为互动展览复核四名参与者的判断。要模拟每个仍可能为真的场景，按时点计算访谈命题.txt 中 30 句话的真假。全部规则、场景表、历轮通知机制都是共同知识。
场景表.csv 每行是一种初始可能，1 为亮，0 为灭，三灯状态始终不变。参与者起初只见到自己那一列的完整代号，不知道行号与灯的状态（能推出来的除外）。每人完美记忆，能区分且只能区分自己的观察历史不同的场景。当前仍可能的场景中，某人的历史与当前行相同的全部行，就是此人在当前行看来可能的情形，包含本行。
‘知道、能断言、确定某事成立’指在此人看来所有可能情形下该事都成立。‘不能断言、不知道某事成立’只是否定这个全称判断。‘认为可能、不能排除’只需有一种。‘能判定真假、能确定亮灭’包括确定为假的情形，‘不能确定真假’说明两种都有可能。合看是把各人的历史合在一起后作判断，不会实际分享信息。某群体的共同知识必须在从当前行沿群体成员中任意一人的不可区分关系走任意有限步（含零步，每步可换人）能到达的所有行成立。嵌套判断逐层在相应行解释，不改变公开的可能场景集。或为相容或，若则为实质蕴涵（前件假时也真）。
按通知记录.txt 顺序执行三轮。每轮通知前，主办方在每一条尚存行上先算好当时所有命题的真假。按记录公布的真值删除与公开通知不符的行。同时各人私下按列出的次序收到自己那两句话在该行的两个真实布尔值，加入自己的历史，别人知道发了哪两题但看不到值。全部通知使用本轮删除和私发前的同一份判断，下一轮再重算。
请交付 result.json，顶层仅含 T0（起初）、T1、T2、T3（相应轮通知完成后），各值为该时点全部尚存行的编号到当时为真的全部命题序号的映射，序号写为从 1 开始的整数升序数组，无则 []。"""
    return prompt, files, out
