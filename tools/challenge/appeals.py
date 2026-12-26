"""Resolve suppression notices, then enumerate defended groups under joint objections."""

from . import table

BIRDS = "鹭鸥雁雀鸢鹤鹊鸠鹰隼燕鹳鹞鸭鹃鸽"
CODES = "ABCDEFGHIJKLMNOP"
SINGLE = [
    "{a}对{b}提出异议。",
    "{b}所提案子，{a}不予认可。",
    "要求将{b}剔除的是{a}，不是{c}。",
    "{b}的反对者名单上添了{a}。",
    "有一方的提案不被另一方认可。前者为{b}，后者为{a}。",
    "{a}与{b}各送一件；仅前一件反对后一件。",
    "关于{b}是否认可{a}，并无记录；相反方向确有反对。",
    "{c}代为宣读{a}对{b}的反对书。",
    "对{a}批驳{b}这件事，{c}只作登记。",
    "被{a}点名反对的不是{c}，而是{b}。",
    "按受驳方在前、发难方在后登记一笔，依次为{b}和{a}。",
    "把‘{b}反对{a}’的两个名字互换才是本件原意。",
]
JOINT = [
    "{a}和{c}联署，反对{b}。",
    "{b}受到{c}与{a}的联合质疑。",
    "{b}、{a}、{c}三方中，末两方联合反对第一方。",
    "{a}、{b}、{c}依次进场，头尾合提一份针对中间那方的反对书。",
    "{c}与{b}意见不合，{a}与前者联名反对后者。",
    "收件人是{b}。署名两方为{a}与{c}，是联名反对书。",
    "若把{a}同{c}拆开，这份针对{b}的异议就不成立。他们是共同提出方。",
    "{c}先签，{a}后签；两家合力驳斥的只有{b}。",
]


def kept(rows, cut):
    struck = set()
    live = []
    for stamp, code, value in sorted(rows, reverse=True):
        if stamp > cut or code in struck:
            continue
        if isinstance(value, str):
            struck.add(value)
        else:
            live.append(value)
    return live


def decide(n, edges):
    # Cache the union of targets for every membership mask.
    hits = [0] * (1 << n)
    for party, objected in edges:
        hits[party] |= objected
    for j in range(n):
        bit = 1 << j
        for start in range(0, 1 << n, bit * 2):
            for left in range(start, start + bit):
                hits[left + bit] |= hits[left]
    valid = []
    stable = 0
    full = (1 << n) - 1
    for group, hit in enumerate(hits):
        if group & hit:
            continue
        # Any challenge with no defeated signer survives in the complement of hit.
        if hits[full ^ hit] & group:
            continue
        valid.append(group)
        stable += group | hit == full
    maximal = []
    for group in reversed(valid):
        if not any(group & old == group for old in maximal):
            maximal.append(group)

    def code(mask):
        return "".join(c for i, c in enumerate(CODES) if mask >> i & 1)

    core = full
    for group in maximal:
        core &= group
    inside = max(bin(x).count("1") for x in valid if not x & ~core)
    return dict(
        defended=len(valid),
        cover=stable,
        maximal=sorted(code(m) for m in maximal),
        inner=sorted(
            code(m) for m in valid if not m & ~core and bin(m).count("1") == inside
        ),
    )


def appeals(rng):
    records = []
    labels = []
    answer = {}
    for room in range(1, 19):
        site = f"H{room:02}"
        names = rng.sample(BIRDS, len(BIRDS))
        labels.append([site, *names])
        members = list(range(16))
        rng.shuffle(members)
        links = []

        def add(stamp, value, text):
            code = f"{site}.{rng.randrange(100000, 1000000)}"
            while any(r[1] == code for r in links):
                code = f"{site}.{rng.randrange(100000, 1000000)}"
            links.append((stamp, code, value))
            records.append(f"{stamp:03}  {code}  {text}\n")
            return code

        def card(stamp, a, b, c, joint):
            text = rng.choice(JOINT if joint else SINGLE).format(
                a=names[a], b=names[b], c=names[c]
            )
            return add(stamp, ((1 << a) | (1 << c if joint else 0), 1 << b), text)

        # Reciprocal pairs deliberately create incomparable maximal sets.
        for m, (a, b) in enumerate(zip(members[::2], members[1::2])):
            for i, j in [(a, b), (b, a)]:
                card(
                    2 * m + 1 + (i == b),
                    i,
                    j,
                    rng.choice([k for k in members if k not in (i, j)]),
                    False,
                )
        for t in range(17, 201):
            if t in (19, 20, 21, 100, 101, 132, 133) or rng.random() < 0.60:
                pos = (
                    -1
                    if t in (19, 20, 21, 100, 101, 132, 133)
                    else rng.randrange(0, t - 1)
                )
                target = links[pos][1]
                text = rng.choice(
                    [
                        "搁置 {} 这一件。",
                        "{} 不再采纳。",
                        "不论 {} 内容为何，停止执行该件。",
                        "撤下 {}。",
                    ]
                ).format(target)
                add(t, target, text)
            else:
                a, b, c = rng.sample(members, 3)
                card(t, a, b, c, rng.random() < 0.62)
        answer[site] = {str(t): decide(16, kept(links, t)) for t in (100, 200)}
    files = {"分厅.csv": table("厅 " + " ".join(CODES), labels)}
    rng.shuffle(records)
    for i in range(30):
        files[f"收件/册{i + 1:02}.txt"] = "".join(records[i::30])
    prompt = """整理十八厅提案异议。分厅.csv 每列字母是本厅的正式提案号，内文一律用各厅自己的鸟名代号。收件目录中的登记条按装订时的散页顺序存放。每行开头为厅内时刻和带厅号的件号。每厅分别重建时刻 100 和 200（都含当刻）的结论，只考虑当时已经登记的件。
每件要么停用本厅更早的一件，要么登记一份异议。只要有任一仍生效的停用件指向某件，该件就不生效，否则生效。停用件本身也能被停用，失效时它的作用完全消失。对同一异议的多份登记各自判断生效与否。文字只说明本件的动作，提及他人没有异议等说法不会影响其他登记。
一份有效异议恰有一个或两个提出方，反对一个目标。联署是不可分割的一份异议。若一组提案含有某份有效异议的全部提出方，就说该组击中那份异议的目标。每厅都在全部 16 个提案上考虑子集，包括空集。
自守组须同时满足两条。组内没有成员被本组击中。对于每份以本组成员为目标的有效异议，无论提出方在组内还是组外，本组都必须击中其至少一个提出方。这里直接使用上述击中定义，不要求反击所用异议的目标先通过任何审查。
请在 result.json 写一个 JSON 对象，外键为 H01 到 H18，每厅下有 "100" 和 "200" 两个键，各对应含以下四字段的对象。
defended 是全部自守组数。cover 是其中击中所有组外提案的组数。maximal 是全部按包含关系极大的自守组列表，即不能再严格包含于任何别的自守组。inner 是包含于所有极大自守组的交集、且在这个限制下成员数最多的全部自守组列表。子集允许取等。两个数用整数，每个组用其正式提案号升序拼成一个字符串，空集用空字符串。列表去重并按字符串字典序升序。只用上述字段。"""
    return prompt, files, answer
