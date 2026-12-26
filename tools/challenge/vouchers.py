"""Reconcile conditional admission vouchers against a corrected sales ledger."""

from collections import defaultdict
from functools import lru_cache

from . import table

CODES = "ABCDEFGHIJKL"
RULES = [
    "净额满四十的场次都收。老客在窗口买的，门槛降到三十，网售老客不降。",
    "只给第一笔有效票。遇折价票还要在开演前至少两天购入才收。正价不问早晚。",
    "东厅网购、西厅窗口均可，反过来购票的也有个例外，须是新客且实付还剩五十以上（含五十）。",
    "当日买当日用的免谈。其余票若没退过款就收，退过的只有退掉的部分不及原价四分之一才收。",
    "往前最近一笔有效票是另一厅的就行。若找不到前一笔，这回须是东厅的正价票。",
    "老客的折价票一概不收。其余要么开演日落在周末，要么购入日落在周末，两个都落在周末的也不收。",
    "本笔之前有效票净额累计不足八十，算上这笔就不低于八十的，才是我要的那一笔。",
    "场次排在周四之前，或排在周六之后，一律收。夹在这两段之间的场次只收西厅票，周五还得是网售。",
    "窗口票得是首笔有效票，网售票得不是首笔有效票。不管哪种，退过款的还须净额严格超过四十。",
    "有效票里已有同一开演日的更早一笔就不收。否则除非是打折又不曾退款的，一概收下。",
    "跟紧挨在前的有效票相比，净额没少而购票渠道换了，或者净额少了而渠道没换，这两种才行。没有前笔就算了。",
    "新客须在东厅、周末开演、没退过款三条里恰好占两条。老客只要符合其中一条就行。",
]
UPDATES = {
    "B": "限前两笔有效票，不再区分折价，须在开演前一天或更早购入。首笔且未退款的免除这个时间要求。",
    "D": "不再看何时买。退款未超过原价四分之一即可，包括未退过的，唯西厅折价票不享受任何待遇。",
    "E": "若找得到最近一笔同渠道的更早有效票，它和本笔须分属两厅。找不到的改看本次是否窗口购入。",
    "G": "本笔之前的有效票里只算正价，累计净额低于七十，加入本笔净额后达到七十才收。本笔本身不论正折。",
    "J": "同开演日的更早有效票数是偶数时才收，零也算偶数。另排除退过款的正价票。",
}


def eligibility(row, before, revised):
    user, member, hall, channel, fare, bought, show, gross, refund = row
    net = gross - refund
    if not net:
        return ""
    first = not before
    east = hall == "东"
    web = channel == "网"
    new = member == "新"
    cut = fare == "折"
    last = before[-1] if before else None
    bal = sum(t[-2] - t[-1] for t in before)
    same = sum(t[6] == show for t in before)
    count = sum((east, show >= 6, not refund))
    flags = [
        net >= (30 if not new and not web else 40),
        first and (not cut or show - bought >= 2),
        east == web or (new and net >= 50),
        bought < show and 4 * refund < gross,
        hall != last[2] if last else east and not cut,
        (new or not cut) and (show >= 6) != (bought >= 6),
        bal < 80 <= bal + net,
        show < 4 or show > 6 or (not east and (show != 5 or web)),
        web != first and (not refund or net > 40),
        not same and (not cut or refund),
        bool(last) and ((net >= last[-2] - last[-1]) != (channel == last[3])),
        count == 2 if new else count >= 1,
    ]
    if revised:
        earlier = [t for t in before if t[3] == channel]
        plain = sum(t[-2] - t[-1] for t in before if t[4] == "正")
        flags[1] = len(before) < 2 and (bought < show or (first and not refund))
        flags[3] = 4 * refund <= gross and (east or not cut)
        flags[4] = hall != earlier[-1][2] if earlier else not web
        flags[6] = plain < 70 <= plain + net
        flags[9] = same % 2 == 0 and (not refund or cut)
    return "".join(c for c, ok in zip(CODES, flags) if ok)


def optimize(bills, rates, previous=None):
    history = defaultdict(list)
    eligible = []
    payments = []
    for row in bills:
        user = row[0]
        eligible.append(eligibility(row, history[user], previous is not None))
        net = row[-2] - row[-1]
        if net:
            history[user].append(row)
        paid = {"-": 0}
        for letter in eligible[-1]:
            rate, cap = rates[letter]
            q, r = divmod(net * rate, 100)
            paid[letter] = min(cap, q + (r > 50 or r == 50 and q % 2))
        payments.append(paid)

    def permitted(mask):
        if any(bin(mask >> i & 15).count("1") > 2 for i in (0, 4, 8)):
            return False
        # B and H together require exactly one of I, K. Two separate
        # sponsors, D and L, cannot appear together without E.
        if mask & 130 == 130 and (mask & 1280) in (0, 1280):
            return False
        return not (mask & 2056 == 2056 and not mask & 16)

    allowed = {m for m in range(4096) if permitted(m)}

    @lru_cache(None)
    def solve(k, mask):
        if k == len(bills):
            if mask not in allowed:
                return None
            return 0, 0, 1, ""
        best = None
        for letter, value in payments[k].items():
            bit = 0 if letter == "-" else 1 << CODES.index(letter)
            if bit & mask:
                continue
            child = solve(k + 1, mask | bit)
            if not child:
                continue
            charge = 3 if previous and previous[k] not in ("-", letter) else 0
            score = (value - charge + child[0], int(bool(bit)) + child[1])
            word = letter + child[3]
            if best is None or score > best[:2]:
                best = (*score, child[2], word)
            elif score == best[:2]:
                best = (*score, best[2] + child[2], min(best[3], word))
        return best

    value, size, ways, word = solve(0, 0)
    solve.cache_clear()
    out = dict(
        eligible=eligible,
        net=value,
        used=size,
        ways=ways,
        allocation=word,
        amounts=[p[t] for t, p in zip(word, payments)],
    )
    if previous:
        out["withdrawn"] = [
            k for k, (a, b) in enumerate(zip(previous, word), 1) if a != "-" and a != b
        ]
    return out


def vouchers(rng):
    ledger = []
    terms = []
    corrections = []
    draft = {}
    final = {}
    for n in range(1, 13):
        store = f"V{n:02}"
        rates = {
            c: (rng.choice([10, 15, 20, 25, 30]), rng.choice([8, 10, 12, 15]))
            for c in CODES
        }
        if n == 1:
            rates = {c: (25, 10) for c in CODES}
        terms.extend([[store, c, *rates[c]] for c in CODES])
        bills = []
        people = list("abcd") * 4
        rng.shuffle(people)
        for idx, u in enumerate(people, 1):
            bought = (idx - 1) // 3 + 1
            show = rng.randint(bought, 7)
            gross = rng.choice([30, 35, 40, 48, 50, 55, 60, 65, 72, 80])
            refund = rng.choice([0, 0, 0, 1, 5, gross // 4, gross // 2, gross])
            row = [
                u,
                "新" if u in "ac" else "老",
                rng.choice("东西"),
                rng.choice("店网"),
                rng.choice("正折"),
                bought,
                show,
                gross,
                refund,
            ]
            ledger.append([store, idx, *row])
            bills.append(row)
        draft[store] = optimize(bills, rates)
        # Voids and reversals both change which later orders count as first.
        for k in sorted(rng.sample(range(16), 4)):
            t = bills[k]
            t[-1] = t[-2] if t[-1] == 0 else 0
            t[3] = "店" if t[3] == "网" else "网"
            corrections.append(f"{store} {k + 1:02} {t[3]} {t[-1]}")
        final[store] = optimize(bills, rates, draft[store]["allocation"])
    rng.shuffle(terms)
    rng.shuffle(ledger)
    files = {
        "销售.csv": table(
            "柜 票号 客 资格 厅 渠道 票种 购入日 开演日 原价 退款", ledger
        ),
        "券额.csv": table("柜 券 百分数 上限", terms),
    }
    for c, rule in zip(CODES, RULES):
        files[f"来函/{c}.txt"] = rule + "\n"
    files[
        "核销口径.txt"
    ] = """每个柜各自处理，客号只在本柜内有意义。票号 1 到 16 是购入先后顺序，同日也用票号排。净额为原价减退款，净额为零是作废票，不得用券，也不参与任何前后关系和累计。来函中的首笔、前笔、已有、同日、累计等历史条件，均只看本柜同一客人的有效票，按购入顺序算，不论先前票是否用了券。往前最近指其中紧挨着的前一张。资格按表不变。日为周一到周日的数字 1 到 7，周末为周六周日。店指窗口，网指网购。退款大于零算退过款。十二封来函各自完整规定一种券的单票资格。
每柜有 A 到 L 各一张券，一张票最多配一张券，也可留空。ABCD、EFGH、IJKL 各为一组，每组至多用两张。若同时用了 B 和 H，则 I 和 K 必须恰用其一。D 与 L 要一起用，须有 E 在场。除此之外不再加限制，均看最终配券。
按本柜该券百分数乘票的净额，四舍六入、正好一半取偶数，取到整数后再与该券上限取小，所得是兑付额。先最大化全柜净收益（原方案为兑付额合计），再最大化用券张数。ways 计同时达到两项最优的不同配券串数。代表取并列之中字典序最小的串，按票号从小到大，每位写券字母或 -，且 - 小于所有字母，字母按 A 到 L 排。空配兑付额记 0。
"""
    prompt = """为十二个戏票柜台分配补贴券。读核销口径.txt、来函和两张表，先把方案写到 draft.json，保留计算文件待复核。顶层以 V01 到 V12 为键，每柜一个对象，字段如下。
eligible 为按票号从 1 到 16 排的十六个字符串组成的数组。每串将该票符合单票资格的券按字母升序拼接，不考虑组限额、搭配及他票占用，空串表示没有。net、used、ways 分别为最优净收益、最优用券张数和同优串数。allocation 是 16 位代表串，amounts 是代表串对应的十六笔兑付额整数数组。作废票也保留相应位置。数字用整数，不加其他字段。"""
    rev = (
        """收到复核通知。对以下每一行，以柜、票号定位，将渠道、退款两列整项替换为末两项给出的值。按更正后历史从头处理，也要重算受影响的后续票。\n"""
        + "\n".join(corrections)
    )
    rev += "\n以下五封来函全文替换，其他信和原核销口径继续适用。\n" + "\n".join(
        f"{c}  {s}" for c, s in UPDATES.items()
    )
    rev += """
现以更正前按全套原口径算出的正确代表串为已经发出的券。原来配了券的票若本次没有保留同一张券，须扣三点撤销费，含已作废票、换券和原券改派他票的情形。逐张原票只扣一次。原本没有配券的票不收撤销费。新方案完全重新配券，所有券都可重派。
保留 draft.json。另交 result.json，沿用原对象结构与优化次序，net 改为兑付额合计减去全部撤销费。amounts 仍填代表串逐票兑付额，不扣费。每柜多加一个 withdrawn 字段，列出新代表串产生撤销费的原票号整数升序数组，不加其他字段。"""
    return prompt, rev, files, dict(draft=draft, revision=final)
