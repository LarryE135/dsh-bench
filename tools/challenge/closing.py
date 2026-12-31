"""Closed-period corrections. Amounts use integer cents throughout."""

from . import shards, table


def split(amount, weights, first):
    parts = [amount * w // sum(weights) for w in weights]
    order = sorted(range(3), key=lambda i: (-(amount * weights[i] % sum(weights)), (i - first) % 3))
    for i in order[:amount - sum(parts)]:
        parts[i] += 1
    return parts


def close(orders, events, cutoff, locked=None):
    chosen = {}
    for received, branch, ref, version, quote, at, action, cents, link in events:
        key = branch, ref
        if received <= cutoff and (key not in chosen or chosen[key][0] < version):
            chosen[key] = (version, quote, at, action, cents, link)
    live = {key: {} for key in orders}
    journal = {}
    for (branch, ref), (_, quote, at, action, cents, link) in sorted(
            chosen.items(), key=lambda e: (e[1][2], e[0])):
        key = branch, quote
        credit = live[key]
        delta = 0
        if action == "PAYBACK" and sum(credit.values()) + cents <= orders[key][0]:
            credit[ref] = cents
            delta = -cents
        if action == "RECALL":
            delta = credit.pop(link, 0)
        journal[branch + "/" + ref] = delta
    balance = {}
    for key, (paid, weights, first) in orders.items():
        name = "/".join(key)
        parts = split(paid - sum(live[key].values()), weights, first)
        if locked is not None:
            parts = [now - old for now, old in zip(parts, locked[name])]
        balance[name] = parts
    return {"lines": journal, "posting": balance}


def closing(rng):
    orders, rows = {}, []
    for store in "NSW":
        for i in range(24):
            order = f"O{i:02}"
            gross = 1000 if i < 3 else rng.randrange(811, 5020)
            weights = [1, 1, 1] if i < 3 else [rng.randint(1, 8) for _ in range(3)]
            orders[store, order] = gross, weights, i % 3
            base = 9 * i

            def add(j, recv, at, n, op="PAYBACK", link=None, version=1, destination=order):
                rows.append([recv, store, f"R{base+j:03}", version, destination, at, op,
                             n, "-" if link is None else f"R{base+link:03}"])

            refund = gross // 5
            add(1, 3, 8, refund)
            rows.append([14] + rows[-1][1:])  # forwarded copy
            add(2, 11, 10, refund)
            add(3, 16, 10, gross - refund)
            add(4, 17, 12, 0, "RECALL", 1)
            add(5, 18, 13, gross - refund - (2 if i == 1 else 0))
            add(6, 19, 14, 0, "RECALL", 1)
            if i >= 3:
                add(7, rng.randrange(4, 26), 7, rng.randrange(1, gross // 2))
                add(8, 27, rng.randrange(8, 16), 0, "RECALL", rng.choice([2, 3, 5, 7]))
                add(1, rng.randrange(9, 22), 9, rng.randrange(1, gross), version=2)
                add(1, 28, 8, refund)  # late resend of an older revision
                add(2, 24, rng.randrange(7, 14), refund, version=2,
                    destination=f"O{3+(i+int(store == 'S'))%21:02}")
                add(5, 25, 13, 0, "VOID", version=2)
                add(3, 23, 11, gross // 2, version=3)
                add(3, 26, 11, 1, version=2)
    locked = close(orders, rows, 10)["posting"]
    workspace = shards(rng, "回执", "收到 店 回执 版 订单 生效 动作 分 原回执", rows, 8)
    workspace["实付.csv"] = table("店 订单 实付分 甲权 乙权 丙权 尾差首位",
                                 [[s, q, n, *w, "甲乙丙"[f]] for (s, q), (n, w, f) in orders.items()])
    workspace["封账.csv"] = table("店 订单 甲 乙 丙",
                                 [[s, q, *locked[s + "/" + q]] for s, q in orders])
    workspace["财务交接.md"] = """三家门店独立编号。日号均在同一月，10 日夜已关账，实际过账数以封账.csv 为准。
现在做两个报表。逐回执工作底稿反映在当时资料下全月业务应有的现金变动，包含已关账日。补记单反映要在本期追加过账的三部门具体数。
全月从每单实付分起算，退款 PAYBACK 必须全额可退，否则整笔不动。RECALL 只撤同店同订单上当时仍生效的那一笔成功退款，恢复其全额。先到的撤销不等后来的退款。重复撤销、找不到、原先未成功的都记 0。VOID 本身不入账。
退单减少净实收，撤销增加。各店各单不可互相垫款。重新过一遍时原本因余额不足被拒的单可能变为成功，处理完一笔后不要回头重试先前拒掉的。
每单按三个权数占比重新分配最终净实收。先各取整分向下取整，再按分数余数从大到小逐个补一分。余数相同由尾差首位开始按甲乙丙循环先后。先算整单再对各部门做差，不能把每次变动单独摊开。
"""
    workspace["渠道切换邮件.txt"] = """我收回昨天说的“以最后收到的一张为准”。回执号只在同店内唯一，转发件不另算。
截止日含当天。先按收到日筛，再按店和回执保留最高版，整条替换，订单也可能改。即使 VOID 也占这个版次。相同版本内容相同，收到日可不同。
用所选版本的生效日升序入账，同一日按回执号升序。生效早于关账日的更正也照此重演，禁止回写关账记录。资料中没有已收到却尚未生效的版本需要等待。
"""
    prompt = """三家门店的退款账有几笔跨期差异，请读财务交接和渠道邮件，先按 20 日收件截止复算，写 draft.json。保留计算文件。
顶层只有 lines 和 posting 两项。lines 按 店/回执 键给出全月逐回执的有符号分数。只列截至本轮截止日（含）已收到的回执，金额为零也要列。截止日后才首次收到的回执不列。posting 按 店/订单 键给出各单应补记的 [甲,乙,丙] 分数，正数增加，列出所有订单。键如 N/R001、N/O00。所有数均用整数。"""
    revision = """20 日那份正确补记已经入账。现在改用 28 日收件截止，渠道又确认了三件事，只在本轮应用。
一、N 店 R002 的第二版其实在 22 日已送达，生效 10 日，仍是 O00 原订单，退款 251 分。随件更正优先于原回执库。
二、S 店 R004 被错标为实单。本轮仅将该回执作废，保留其编号。
三、W 店 O01 的尾差首位从本次结算起改为丙，已经入账的账单保持原样。
保留 draft.json 原样，另交 result.json。仍交完整 lines 和全体 posting，后者现在只填相对 20 日正确入账结果还需追加的差额。再加 changed，列出两版 lines 金额不同的全部 店/回执 键，按字符串升序。只为比较变化，缺项按零看待。不加其他字段。"""
    first = close(orders, rows, 20, locked)
    paid = close(orders, rows, 20)["posting"]
    amendments = [[22, "N", "R002", 2, "O00", 10, "PAYBACK", 251, "-"],
                  [26, "S", "R004", 2, "O00", 12, "VOID", 0, "-"]]
    revised = dict(orders)
    revised["W", "O01"] = (*orders["W", "O01"][:2], 2)
    second = close(revised, rows + amendments, 28, paid)
    second["changed"] = sorted(k for k, v in second["lines"].items() if first["lines"].get(k, 0) != v)
    return prompt, revision, workspace, {"draft": first, "revision": second}
