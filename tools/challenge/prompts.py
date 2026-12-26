"""Recover a theatre cue book, including retroactive corrections to quoted directions."""

from . import table

NAMES = "山川星月云海雨雪风雷松竹梅兰荷菊"
CODES = "ABCDEFGHIJKLMNOP"
CUES = [
    "从{a}循{a}的箭头到{b}，两端也收进来，整段倒排，方向照旧。",
    "由{b}迎着{a}的箭头走到{a}，两位都别动，中间的倒排并各翻一次箭头。",
    "循{c}箭头由{a}去{b}，略去出发那张，收下抵达那张，把所取第一张挪到队末。",
    "起自{a}，迎着{b}箭头向{c}，起牌算，终牌不算，把最后一张提到队首。",
    "沿钟面从{c}走到{a}，自{c}这张起隔一张翻一张，先翻{c}，到{a}为止，轮到它也翻。",
    "从{b}逆钟面去{a}，起点不计，抵达时停。路上数到双数的翻箭头，终牌也参与数数。",
    "让{b}与{a}对调，只有原来排在较小座号的那张翻箭头。",
    "顺{b}箭头从{a}走{n}步，落脚那张和{c}换座。",
    "背着{a}箭头从{a}这张算第一张，第{n}张翻箭头，{c}也翻，若重了只翻一次。",
    "{b}与{c}箭头相反才让{a}翻箭头，若相同让{b}与{c}同时翻，别动{a}。",
    "站在{a}沿钟面找{b}和{c}，把后碰到的那张与{a}交换，先碰到的那张翻箭头。",
    "按{b}箭头从{a}到{c}，含两端，将这整段中箭头与{b}相同的那些牌倒排到这些牌原占的座位上。",
    "逆钟面从{a}到{b}，含两端，将箭头与{c}相反的牌按遇见次序排到整段最前，其余牌也依次紧跟。",
    "从{b}循{a}的箭头直到{c}，两端都要。这段若有偶数张就将全段倒排，奇数张就只翻正中那张的箭头。",
    "从{a}顺钟面点到{b}，只翻两者之间的牌，唯独{c}即便夹在里面也照旧。",
    "逆着{c}箭头由{a}走到{b}，含两端，沿途两两换位，第一、二张换，第三、四张换，依此类推，落单的不换。",
]


def step(board, facing, op, actors, n):
    a, b, c = actors

    def arc(x, y, d):
        start = board.index(x)
        return [
            (start + d * i) % 16 for i in range((d * (board.index(y) - start)) % 16 + 1)
        ]

    def assign(ix, cards):
        for i, t in zip(ix, cards):
            board[i] = t

    def turn(items):
        for t in set(items):
            facing[t] *= -1

    def reverse(ix):
        assign(ix, [board[i] for i in reversed(ix)])

    def exchange(x, y):
        reverse([board.index(x), board.index(y)])

    if op == 0:
        reverse(arc(a, b, facing[a]))
    elif op == 1:
        middle = arc(b, a, -facing[a])[1:-1]
        reverse(middle)
        turn(board[i] for i in middle)
    elif op in (2, 3):
        ix = arc(a, b, facing[c])[1:] if op == 2 else arc(a, c, -facing[b])[:-1]
        off = 1 if op == 2 else -1
        assign(ix, [board[i] for i in ix[off:] + ix[:off]])
    elif op == 4:
        turn(board[i] for i in arc(c, a, 1)[::2])
    elif op == 5:
        turn(board[i] for i in arc(b, a, -1)[2::2])
    elif op == 6:
        turn([min((a, b), key=board.index)])
        exchange(a, b)
    elif op == 7:
        exchange(board[(board.index(a) + n * facing[b]) % 16], c)
    elif op == 8:
        turn([board[(board.index(a) - (n - 1) * facing[a]) % 16], c])
    elif op == 9:
        turn([a] if facing[b] != facing[c] else [b, c])
    elif op == 10:
        x, y = sorted([b, c], key=lambda t: len(arc(a, t, 1)))
        exchange(a, y)
        turn([x])
    elif op == 11:
        reverse([j for j in arc(a, c, facing[b]) if facing[board[j]] == facing[b]])
    elif op == 12:
        ix = arc(a, b, -1)
        assign(ix, sorted([board[i] for i in ix], key=lambda t: facing[t] == facing[c]))
    elif op == 13:
        ix = arc(b, c, facing[a])
        if len(ix) % 2:
            turn([board[ix[len(ix) // 2]]])
        else:
            reverse(ix)
    elif op == 14:
        turn(board[i] for i in arc(a, b, 1)[1:-1] if board[i] != c)
    elif op == 15:
        ix = arc(a, b, -facing[c])
        for i in range(0, len(ix) - 1, 2):
            reverse(ix[i : i + 2])
    else:
        raise ValueError(op)


def prompts(rng):
    files = {}
    charts = []
    script = []
    draft = {}
    revision = {}
    changes = []
    for num in range(1, 21):
        place = f"R{num:02}"
        cast = rng.sample(NAMES, 16)
        board = rng.sample(CODES, 16)
        facing = {t: rng.choice([-1, 1]) for t in CODES}

        def snap():
            return "".join(t if facing[t] == 1 else t.lower() for t in board)

        initial = snap()
        charts.append([place, initial, *cast])
        left, right, third = rng.sample(CODES, 3)
        begin = rng.randint(8, 29)
        end = rng.randint(102, 147)
        changes.append(f"{place}  {begin}—{end}  {left}{right}{third}")
        events = list(range(len(CUES))) * 10
        rng.shuffle(events)
        stages = []
        for seq, op in enumerate(events, 1):
            people = rng.sample(CODES, 3)
            narrator = rng.choice(people)
            names = ["我" if x == narrator else cast[CODES.index(x)] for x in people]
            n = rng.randint(2, 15)
            msg = CUES[op].format(a=names[0], b=names[1], c=names[2], n=n)
            speaker = cast[CODES.index(narrator)]
            script.append(f"{place} {seq:03} {speaker}「{msg}」\n")
            stages.append((op, people, n))

        def replay(fix):
            history = []
            board[:] = initial.upper()
            facing.update({t.upper(): 1 if t.isupper() else -1 for t in initial})
            for seq, (op, people, n) in enumerate(stages, 1):
                if fix and begin <= seq <= end:
                    alias = {left: right, right: third, third: left}
                    people = [alias.get(t, t) for t in people]
                if fix and seq % 11 == 0 and op in (7, 8):
                    n = 17 - n
                step(board, facing, op, people, n)
                history.append(snap())
            return history

        old, new = replay(False), replay(True)
        draft[place] = old[19::20]
        mismatch = [i for i, (x, y) in enumerate(zip(old, new), 1) if x != y]
        revision[place] = dict(
            boards=new[19::20],
            first=min(mismatch, default=0),
            changed=len(mismatch),
            drift=[
                sum(x != y for x, y in zip(a, b))
                for a, b in zip(old[19::20], new[19::20])
            ],
        )
    files["台账.csv"] = table("台 开场 " + " ".join(CODES), charts)
    rng.shuffle(script)
    for i in range(32):
        files[f"提词/夹{i + 1:02}.txt"] = "".join(script[i::32])
    prompt = """复原二十个小剧场的环形字牌演出。台账.csv 给开场状态和本台 A 至 P 各牌的别名。十六个固定座位按钟面方向编号 1 到 16，16 的下一位为 1。状态串从 1 号位顺钟面逐位写牌号，该牌箭头指顺钟面用大写，逆钟面用小写。移动时箭头跟牌走，翻箭头只切换方向，倒排只颠倒牌序，二者互不附带。
按台分开，依提词目录散装台词行首的本台序号 001 至 160 执行。说话人是引号前的牌，台词中的我就是它。点名全指牌，不指座位。循、顺、按某箭头是按该牌箭头指的方向走，迎着、背着、逆着则走相反方向。沿钟面即顺钟面。走一步才到相邻座，走到某牌即第一次碰见就停。所有指向、条件、点名、选段和座次一律看该句刚开始时的状态。队首和队末按行进顺序定，重新排列仅占选中牌原来的那批座，按行进顺序依次放回。交换同一张牌不产生变化。未指明的牌和方向不变。
请把每台各自执行完第 20、40、60、80、100、120、140、160 句后的八个状态串依次放入一个数组。draft.json 为以台号 R01 至 R20 为键、以上述数组为值的对象。稍后会发回补记，保留计算文件。"""
    revision_prompt = (
        """另做订正版 result.json，不覆盖 draft.json。各台从原开场重新演，以下两项同时应用。
一、表中本台闭区间内台词抄错牌名，按末列三个大写牌号做一次同时替换。第一个实指第二个，第二个实指第三个，第三个实指第一个。台词中的我也按原说话人解析成牌号后参加这一次替换。其余牌不变，不改开场座次或方向。
"""
        + "\n".join(changes)
        + """
二、各台全部序号为 11 的倍数的句子中，若有阿拉伯数字写出的步数或第几张，把那个数 n 改为 17 减 n。不限于上表区间，不改序号或汉字写的数。
仍用台号作键，值改成四字段对象。boards 为订正后的八个状态串数组。first 是两种演法第一次在句末出现不同状态的序号，始终相同则填 0。changed 为 160 个句末中状态不同的个数。drift 是八个记录时刻各自状态串中不同字符的个数依次组成的数组，按座位逐个比较，区分大小写。三个比较都以正确的未订正演法为原版。数用整数，不加其他字段。"""
    )
    return prompt, revision_prompt, files, dict(draft=draft, revision=revision)
