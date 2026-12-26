"""State reconstruction from corrections, branches, timetable feeds and fault reports."""

from collections import Counter, defaultdict, deque
from itertools import combinations

from . import shards, table


def parcels(rng):
    records = []
    for seq in range(1, 3801):
        kind = rng.choice(["in"] * 3 + ["move"] * 5 + ["ship"] * 3)
        sku = rng.choice("ABCD")
        a, b = rng.sample(list("WXYZ"), 2)
        for rev in range(1, 3 if seq % 5 == 0 else 2):
            records.append(
                [
                    seq,
                    rev,
                    rng.randint(1, 54) if rev == 1 else rng.randint(55, 109),
                    sku,
                    kind,
                    a,
                    b,
                    rng.randint(1, 22),
                    int(rev > 1 and rng.random() < 0.2),
                ]
            )
    recall = set(
        rng.sample([s for s, v, _, _, op, *_ in records if op == "in" and v == 1], 128)
    )
    ws = shards(
        rng,
        "records",
        "seq rev logged sku kind src dst qty cancel",
        records + records[::19],
        19,
    )
    ws["recall.csv"] = table("source", [[i] for i in sorted(recall)])
    ws["protocol/revisions.md"] = (
        """相同 seq 和 rev 的重复导出完全相同，只计一次。对每个截止日，先过滤 logged 不晚于当天，再取每个 seq 最高 rev，所选 cancel=1 则整笔不存在。余下按整数 seq 递增重放，不按 logged 顺序。所有仓库期初为空。新快照必须从头重放，前次的成功和拒绝均可改变。"""
    )
    ws[
        "protocol/stock.md"
    ] = """in 在 src 该商品队尾增加 qty 件，原批次为整数 seq。move 或 ship 先检查 src 同 sku 总量，若不足则整笔拒绝，任何队列不变。够则按当前仓到达先后逐批扣减，允许拆分。move 把拆出的每段保持顺序追加至 dst 队尾，原批次不变，跨多次搬运后也不按原批次重排。ship 出库。仅 move 使用 dst。
recall.csv 指出需要追踪的原批次，只作事后追溯，不影响流水。供货清单按每笔成功 ship 中命中的原批次分别合并数量。"""

    def run(day):
        visible = {}
        for v in records:
            if v[2] <= day:
                visible[v[0]] = v
        stores = defaultdict(deque)
        rejected = []
        traced = Counter()
        for seq, _, _, sku, op, a, b, qty, cancel in visible.values():
            if cancel:
                continue
            q = stores[sku, a]
            if op == "in":
                q.append([seq, qty])
            elif sum(n for origin, n in q) < qty:
                rejected.append(seq)
            else:
                while qty:
                    origin, n = q.popleft()
                    count = min(qty, n)
                    if n > count:
                        q.appendleft([origin, n - count])
                    qty -= count
                    if op == "move":
                        stores[sku, b].append([origin, count])
                    elif origin in recall:
                        traced[seq, origin] += count
        closing = [
            [s, a, sum(n for _, n in q), q[0][0], sum(n for k, n in q if k in recall)]
            for (s, a), q in sorted(stores.items())
            if q
        ]
        return {
            "rejected": rejected,
            "closing": closing,
            "trace": [[s, k, v] for (s, k), v in sorted(traced.items())],
        }

    return (
        "按 protocol 两份文件和 recall.csv 复盘 records 下的日志。输出 early 和 late，分别代表截至第 60、100 日的对象。每个对象只含 rejected（拒绝的整数 seq 升序列表）、closing（非空组的 [sku,仓名,总件数,队首原批次,待追踪剩余件数]，按 sku 和仓名升序）及 trace（[出库 seq,命中原批次,件数]，只列正数，按前两项升序）。seq 和所有原批次均为 JSON 整数。",
        ws,
        {"early": run(60), "late": run(100)},
    )


def branches(rng):
    keys = [f"k{i:02}" for i in range(17)]
    base = {k: rng.randrange(1, 8) for k in keys}
    records = []
    requested = []
    # Parent ids always precede children. Fallbacks to root keep multiple lines alive.
    for i in range(1, 3901):
        line = (i - 1) // 30 * 30
        parent = rng.randint(line, i - 1) if line and i % 30 != 1 else 0
        if i % 4 == 0:
            a = rng.randint(max(0, i - 80), i - 1)
            b = rng.randint(max(0, i - 130), i - 1)
            records.append([i, "join", a, b, "-", 0])
        else:
            records.append([i, "put", parent, 0, rng.choice(keys), rng.randrange(12)])
        if i % 47 == 0:
            requested.append(i)
    ws = shards(
        rng, "parts", "seq op left right key value", records + records[::15], 21
    )
    ws["base.csv"] = table("key value", base.items())
    ws["heads.csv"] = table("seq", [[i] for i in requested])
    ws[
        "history.md"
    ] = """合并所有 parts，重复的 seq 内容相同。版本 0 是 base.csv。put 的父亲只有 left，复制其状态并把 key 改为 value，值 0 也保留。join 的父亲为 left 与 right，忽略 key 与 value。父版本号严格更小。任一父版本无效时本版本为 blocked，不再做其他处理。
每次 join 独立寻找双方共同祖先，包含版本自身，沿所有父边回溯。选最大整数 seq 为合并基点，不能只沿左父链。基点即使不是最近一代也按此规则。"""
    ws["resolution.md"] = (
        """逐键与合并基点比较，左右相同直接采用，仅一边改变时采用改变值。两边均改变且彼此不同时记冲突。单次 join 若冲突键超过 1 个，整个版本标为 failed 并且无效。只有 1 个冲突则选择与基点差的绝对值更小的那边，相同选左。没有冲突或成功裁定的版本有效。blocked 也无效。"""
    )
    states = {0: base}
    ancestors = {0: {0}}
    failed = []
    blocked = []
    fixes = []
    for i, kind, a, b, k, v in records:
        if a not in states or b not in states:
            blocked.append(i)
            continue
        if kind == "put":
            obj = states[a].copy()
            obj[k] = v
        else:
            root = max(ancestors[a] & ancestors[b])
            obj = {}
            bad = []
            for key in keys:
                old, x, y = [states[t][key] for t in [root, a, b]]
                if x == old:
                    obj[key] = y
                elif y == old or x == y:
                    obj[key] = x
                else:
                    bad.append(key)
                    obj[key] = min([x, y], key=lambda n: abs(n - old))
            if len(bad) > 1:
                failed.append([i, root, bad])
                continue
            if bad:
                fixes.append([i, root, bad[0], obj[bad[0]]])
        states[i] = obj
        ancestors[i] = ancestors[a] | ancestors[b] | {i}
    heads = [[t, states.get(t)] for t in requested]
    return (
        "按 history.md 和 resolution.md 重建各版本。failed 列出 [版本序号,基点序号,字典升序冲突键列表]，blocked 为受阻版本序号列表，fixes 为成功裁定的 [版本序号,基点序号,冲突键,采用值]，heads 为 heads.csv 指定的 [版本序号,完整键值对象或无效时 null]。四个列表均按版本序号数值升序排列，序号用 JSON 整数。",
        ws,
        {"failed": failed, "blocked": blocked, "fixes": fixes, "heads": heads},
    )


def transit(rng, *, free_transfers=False):
    feeds = []
    stops = list("ABCDEFGHIJKLMN")
    delays = {s: rng.randint(3, 16) for s in stops}
    for i in range(2600):
        a, b = rng.sample(stops[:-1], 2)
        dep = rng.randrange(1440)
        for v in range(1, 3 if i % 4 == 0 else 2):
            t = dep + rng.randrange(11)
            feeds.append(
                [
                    f"T{i:04}",
                    v,
                    rng.randrange(105),
                    a,
                    b,
                    rng.choice("ABCDE"),
                    t,
                    t + rng.randint(3, 42),
                    rng.randint(1 if free_transfers else 4, 32),
                    int(rng.randrange(10) == 0),
                ]
            )
    questions = [
        [f"P{i:02}", *rng.sample(stops, 2), rng.randint(10, 1270), rng.randint(60, 90)]
        for i in range(42)
    ]
    if free_transfers:
        # A delayed revision creates a free round trip. The best prefix at Y alone
        # cannot decide the lexicographically smallest *complete* itinerary.
        delays.update(dict.fromkeys("WXYZ", 5))
        feeds.extend([
            ["U001", 1, 10, "X", "Y", "E", 20, 30, 5, 0],
            ["U002", 1, 10, "Y", "Z", "E", 31, 40, 4, 0],
            ["U002", 2, 50, "Y", "Z", "E", 31, 40, 2, 0],
            ["U003", 1, 10, "Z", "Y", "E", 41, 50, 3, 0],
            ["U004", 1, 10, "Y", "W", "E", 51, 60, 5, 0],
            ["U000", 1, 80, "Y", "W", "E", 51, 60, 5, 0],
        ])
        questions.extend([[q, "X", "W", 10, d] for q, d in (("P42", 49), ("P43", 50), ("P44", 80))])
    ws = shards(
        rng,
        "feeds",
        "id rev issued src dst line depart arrive fare cancelled",
        feeds + feeds[::27],
        17,
    )
    ws["transfers.csv"] = table("station minutes", delays.items())
    ws["requests.csv"] = table("id src dst start cutoff", questions)
    ws[
        "dispatch.md"
    ] = """所有时间为同一日的分钟。每个请求独立使用 issued ≤ cutoff 的班次公告，按班次 id 取最高 rev，再删除 cancelled 为 1 的班次。重复导出的相同版本只算一次。第一段从指定站开始，depart 不早于 start。后续只能在同站换乘。允许无限等待。
若相邻段 line 相同，前段 arrive ≤ 后段 depart 即可，且后段票款减 3，最低 0，等候再久仍享受。不同线必须预留 transfers.csv 中本站分钟数，恰好够也行，票价不减，换线次数加一。没有首段优惠。"""
    ws["objective.md"] = (
        """到达目标站就结束。依次最小化到达时刻、合计实付票款、换线次数、途经班次 id 列表的字典序。中转更早不一定更优。结果按请求 id 对应 [到达时刻,实付,换线次数,班次 id 列表]，无法到达填 null。"""
    )

    if free_transfers:
        ws["objective.md"] += "允许再次经过中间站，等价路线比较完整的班次列表，不额外偏好段数更少的行程。"

    def journey(a, b, t, cut):
        active = {}
        for row in feeds:
            if row[2] <= cut:
                active[row[0]] = row
        arrivals = defaultdict(list)
        arrivals[a].append((t, None, 0, 0, []))
        for ident, _, _, x, y, line, d, e, f, cancel in sorted(
            active.values(), key=lambda r: r[6]
        ):
            if cancel or d < t or x == b:
                continue
            possible = []
            for when, prev, cost, changes, path in arrivals[x]:
                switch = prev is not None and prev != line
                if when + delays[x] * int(switch) <= d:
                    possible.append(
                        (
                            cost + max(0, f - 3 * (line == prev)),
                            changes + int(switch),
                            path + [ident],
                        )
                    )
            if possible:
                arrivals[y].append((e, line, *min(possible)))
        return min(([e, c, n, p] for e, _, c, n, p in arrivals[b]), default=None)

    return (
        "根据 dispatch.md 与 objective.md 重建 feeds 的每个历史截面，计算 requests.csv 内全部行程。只需 journeys 字段，为请求 id 到规定结果的映射。",
        ws,
        {"journeys": {i: journey(*args) for i, *args in questions}},
    )


def repair(rng):
    tools = []
    gates = []
    log = []
    needs = []
    plans = {}
    for i in range(20):
        site = f"D{i:02}"
        sources = [f"A{j:02}" for j in range(14)]
        cost = {k: rng.randint(1, 7) for k in sources}
        groups = {
            k: rng.choice(["p", "q", "r"]) if rng.randrange(4) == 0 else "-"
            for k in sources
        }
        tools.extend([site, k, cost[k], groups[k]] for k in sources)
        working = set()
        for k in sources:
            for rev in range(1, 9):
                issued = rng.randint(0, 126)
                state = int(rng.randrange(7) == 0)
                log.append([site, k, rev, issued, state])
                if issued <= 90:
                    working.discard(k)
                    if state:
                        working.add(k)
        circuit = []
        keys = list(sources)
        for j in range(22):
            k = f"B{j:02}"
            pool = sources if j < 10 else keys
            args = rng.sample(pool, 4)
            count = rng.choice([2, 3])
            circuit.append((k, count, args))
            gates.append([site, k, count, "|".join(args)])
            keys.append(k)
        targets = [*keys[-3:], rng.choice(keys[14:23])]
        needs.append([site, "|".join(targets)])
        todo = sorted(set(sources) - working)
        winners = []
        optimum = None
        for size in range(len(todo) + 1):
            if optimum and size > optimum[0]:
                break
            for ids in combinations(todo, size):
                score = (sum(cost[k] for k in ids), size)
                if optimum is not None and score > optimum:
                    continue
                locks = [groups[k] for k in ids if groups[k] != "-"]
                if len(locks) != len(set(locks)):
                    continue
                ok = working.union(ids)
                for k, threshold, inputs in circuit:
                    if len(ok.intersection(inputs)) >= threshold:
                        ok.add(k)
                if not ok.issuperset(targets):
                    continue
                if score != optimum:
                    winners = []
                    optimum = score
                winners.append(ids)
        if winners:
            chosen = list(min(winners))
            mandatory = sorted(set.intersection(*map(set, winners)))
            plans[site] = [optimum[0], chosen, len(winners), mandatory]
        else:
            plans[site] = None
    ws = shards(rng, "status", "site id rev issued ok", log + log[::12], 14)
    ws.update(shards(rng, "network", "site id threshold inputs", gates, 8))
    ws["schedule.csv"] = table("site targets", needs)
    ws["cost.csv"] = table("site id cost group", tools)
    ws[
        "service.md"
    ] = """站点独立。只保留 issued ≤ 90 的状态记录，按站点和基础设备 id 取 rev 最大的一行，完全重复行算一次。ok 为 1 则可用，缺报或为 0 则不可用。仅可修复不可用的基础设备，花费见 cost.csv。group 非短横线的同组最多选一台，不计原本可用的设备。修复后视为可用。
network 各部件 id 为 B 开头，inputs 以竖线分隔。其可用输入数达到 threshold 才可用。无环，不能直接修部件。输入可被任意多部件共享。schedule 中 targets 用竖线分隔，必须全部可用。"""
    ws["plan.md"] = (
        """优先令总花费最少，其次修复台数最少。保留这两项共同最优的所有修复集合，不计修复顺序。代表方案取各集合内部按 id 升序后字典序最小者，必修设备为全部最优集合的交集，按 id 升序。若无需修复，仅有一个空集方案。"""
    )
    return (
        "按 service.md 与 plan.md 结合 status、network、cost.csv、schedule.csv 输出 plans。每个站点映射到 [总花费,代表方案 id 列表,共同最优集合个数,必修 id 列表]。无解则该站点映射到 null。",
        ws,
        {"plans": plans},
    )
