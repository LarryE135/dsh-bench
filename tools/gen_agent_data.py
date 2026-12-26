#!/usr/bin/env python3
"""生成 agent_v2 的八道数据题。以不同种子生成外部题库，不能把同模板变体当独立簇。"""

import argparse
import csv
import io
import json
from collections import Counter, defaultdict
from pathlib import Path
import random
import sys

SEED = 1214


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def csv_text(header, rows):
    buf = io.StringIO(newline="")
    w = csv.writer(buf)
    w.writerow(header.split())
    w.writerows(rows)
    return "\ufeff" + buf.getvalue()


def shards(rng, folder, header, rows, count=12):
    rng.shuffle(rows)
    return {f"{folder}/p{i:02d}.csv": csv_text(header, rows[i::count]) for i in range(count)}


def freight(rng):
    """跨月冲正、分段计费、尾差分配。"""
    rates = [(0, 9, 6), (35, 11, 5), (63, 7, 4)]
    rows, bills, audit = [], defaultdict(list), Counter()
    for i in range(1800):
        oid, account = f"{i:06}", f"C{rng.randrange(14):02}"
        day, qty = rng.randrange(90), rng.randint(2, 18)
        late = rng.randrange(6) == 0
        edits = [(1, day, qty, "OK")]
        if rng.random() < 0.55:
            edits.append((2, min(89, day + 4), qty + 3, rng.choice(["OK", "VOID"])))
        for rev, d, q, status in edits:
            received = 95 if late and rev == 2 else d
            rows.append((oid, account, rev, d, q, status, received))
            if received <= 90:
                latest = (d, q, status)
        d, q, status = latest
        if status == "VOID":
            audit[account] += 1
            continue
        bills[account, d // 30].append((d, oid, q))
    lines, total, rebate = [], Counter(), []
    for (a, month), items in sorted(bills.items()):
        used = cost = 0
        for day, oid, qty in sorted(items):
            _, hi, lo = max(r for r in rates if r[0] <= day)
            first = min(qty, max(0, 400 - used))
            cost += first * hi + (qty - first) * lo
            used += qty
        lines.append([a, month, used, cost])
        total[a] += cost
    # 按整数余数计算，不依赖浮点舍入
    pool, denom = 12347, sum(total.values())
    shares = {a: divmod(v * pool, denom) for a, v in total.items()}
    winners = sorted(shares, key=lambda a: (-shares[a][1], a))[: pool - sum(x[0] for x in shares.values())]
    for a in sorted(total):
        v = shares[a][0] + (a in winners)
        rebate.append([a, v, total[a] - v])
    ws = shards(rng, "shipments", "id customer rev day units status received", rows)
    ws["contracts/rates.csv"] = csv_text("from_day first rest", rates)
    ws[
        "contracts/terms.md"
    ] = """按最终 day 的整除商 day//30 分月（0 起算）。每客户每月按 (day,id) 升序累计件数。
每单采用当日已生效、from_day 最大的费率。月累计前 400 件按 first，超过的部分按 rest，每件单价单位为分，跨档订单分段。
全期共返还 12347 分，按客户全期毛费占比分配。各自向下取整，剩余每分依次给小数余数最大者，每户至多补一分，同余数按客户号升序。
"""
    return (
        "按 contracts/ 下的协议结算 shipments/ 的全部分片。仅使用 received<=90 的行，每个 id 在全局取最大 rev，再剔除 VOID。"
        "输出 months 为 [customer,月号,件数,毛费] 行列表（仅有有效订单的组），void 为客户到作废订单数的映射（仅非零），"
        "settlement 为 [customer,返还分,实收分] 行列表（仅有有效订单的客户）。两个列表均按前面的分组键升序。",
        ws,
        {"months": lines, "void": dict(audit), "settlement": rebate},
    )


def stock(rng):
    """事件流上的跨库 FIFO 批次溯源。"""
    ledger, lots, shipped, denied = [], defaultdict(list), Counter(), []
    for seq in range(1250):
        item = f"P{rng.randrange(6)}"
        src, dst = rng.sample("ABCD", 2)
        op = rng.choice(["IN", "IN", "MOVE", "OUT", "OUT"])
        qty = rng.randint(1, 30)
        price = rng.randint(10, 90) if op == "IN" else 0
        ledger.append([seq, item, op, src, dst, qty, price])
        bucket = lots[item, src]
        if op == "IN":
            bucket.append([seq, qty, price])
        elif sum(x[1] for x in bucket) < qty:
            denied.append(seq)
        else:
            while qty:
                origin, avail, cost = bucket[0]
                take = min(qty, avail)
                if op == "MOVE":
                    lots[item, dst].append([origin, take, cost])
                else:
                    shipped[item] += take * cost
                qty -= take
                bucket[0][1] -= take
                if not bucket[0][1]:
                    bucket.pop(0)
    closing = [
        [it, wh, sum(t[1] for t in q), sum(t[1] * t[2] for t in q), q[0][0]]
        for (it, wh), q in sorted(lots.items())
        if q
    ]
    ws = shards(rng, "journal", "seq sku op src dst qty price", ledger + rng.sample(ledger, 80))
    ws["warehouse.md"] = """所有库初始为空。IN 在 src 尾部入库，price 是单件成本，seq 为原始批次号。
OUT 和 MOVE 从 src 按该库该商品到达先后逐批扣减，不足则整笔拒绝且不改变库存。
MOVE 按取出顺序追加到 dst 尾部，保留原始批次号和成本，允许分批。即使原始入库很早，在新库也排在已有库存之后。
只有 MOVE 使用 dst。OUT 按实际出库成本入账。"""
    return (
        "根据 warehouse.md 重放 journal/ 内所有分片，重复导出的 seq 只算一次，按 seq 数值升序处理。"
        "输出 rejected 为被拒 seq 列表（处理顺序），sold 为 sku 到 OUT 总成本的映射（仅非零），"
        "closing 为 [sku,仓库,剩余件数,剩余总成本,队首原始批次号] 行列表，略去空组，按 sku、仓库升序。",
        ws,
        {"closing": closing, "sold": dict(shipped), "rejected": denied},
    )


def sla(rng):
    """工作日历与重叠暂停区间。"""
    shifts, pauses, cases, details = [], [], [], []
    for team in "ABC":
        for day in range(28):
            if day % 7 == 6:
                continue
            start = 1440 * day + rng.randint(420, 560)
            shifts.extend([(team, start, start + 240), (team, start + 300, start + 560)])
    for i in range(640):
        cid, team = f"T{i:04}", rng.choice("ABC")
        begin = rng.randrange(36000)
        end = begin + rng.randint(90, 4100)
        budget = rng.choice([120, 300, 600])
        cases.append((cid, team, begin, end, budget))
        stops = []
        for _ in range(rng.randrange(6)):
            t = rng.randint(begin - 150, end)
            stop = (t, t + rng.randint(60, 620))
            pauses.append((cid, *stop))
            stops.append(stop)
        elapsed = 0
        for who, a, b in shifts:
            if team != who:
                continue
            pos, limit = max(a, begin), min(b, end)
            for x, y in sorted(stops):
                elapsed += max(0, min(x, limit) - pos)
                pos = max(pos, y)
            elapsed += max(0, limit - pos)
        details.append((team, elapsed, elapsed - budget, cid))
    stats = []
    for team in "ABC":
        vals = sorted(d[1] for d in details if d[0] == team)
        stats.append(
            [
                team,
                len(vals),
                sum(d[2] > 0 for d in details if d[0] == team),
                sum(vals),
                vals[(95 * len(vals) - 1) // 100],
            ]
        )
    worst = [[cid, over] for _, _, over, cid in sorted(details, key=lambda d: (-d[2], d[3])) if over > 0][:12]
    ws = shards(rng, "holds", "id start stop", pauses)
    ws["tickets.csv"] = csv_text("id team opened closed budget", cases)
    ws["shifts.csv"] = csv_text("team start stop", shifts)
    return (
        "根据 tickets.csv 核算每个工单的服务分钟数。时间为统一分钟坐标，所有区间均左闭右开。"
        "只计 opened 到 closed 中属于该团队 shifts.csv 排班且未被 holds/ 中该工单任一暂停区间覆盖的部分。"
        "超出 budget 才违约。输出 teams 为 [team,工单总数,违约数,服务分钟总和,P95] 行列表，团队升序。"
        "P95 对团队所有工单升序取第 ceil(0.95*n) 项（1 起算）。输出 worst 为超时最多的 12 笔违约 [id,超时分钟]，"
        "按超时降序再按 id 升序。zero 为服务分钟数为零的工单数。",
        ws,
        {"teams": stats, "worst": worst, "zero": sum(d[1] == 0 for d in details)},
    )


def election(rng):
    """偏好票更正以及逐轮淘汰。"""
    names = list("ABCDEFGH")
    records, ballots, void = [], [], 0
    for i in range(2200):
        for rev in range(1, rng.choice([2, 2, 3, 4])):
            ranking = rng.sample(names, rng.randrange(1, 6))
            weight, cancel = rng.randint(1, 5), rng.randrange(11) == 0
            records.append([i, rev, "".join(ranking), weight, int(cancel)])
        if cancel:
            void += 1
        else:
            ballots.append((ranking, weight))
    # 确保首轮必须用平票规则。追加只含第一志愿的票，仍会触发后续耗尽。
    votes = Counter()
    for ballot, weight in ballots:
        votes[ballot[0]] += weight
    low, second = sorted(names, key=votes.get)[:2]
    for extra in range(votes[second] - votes[low]):
        records.append([2200 + extra, 1, low, 1, 0])
        ballots.append(([low], 1))
    left, history, rounds = set(names), [], []
    while left:
        counts = dict.fromkeys(sorted(left), 0)
        exhausted = 0
        for ballot, w in ballots:
            key = next((k for k in ballot if k in left), None)
            if key:
                counts[key] += w
            else:
                exhausted += w
        win = next((k for k, v in counts.items() if 2 * v > sum(counts.values())), None)
        if len(left) == 1:
            win = next(iter(left))
        drop = (
            None
            if win
            else min(left, key=lambda k: ([counts[k]] + [h[k] for h in reversed(history)], -ord(k)))
        )
        rounds.append([counts, exhausted, drop])
        if win:
            break
        left.remove(drop)
        history.append(counts)
    ws = shards(rng, "polls", "voter rev ranking weight cancel", records)
    ws["rules.md"] = """候选人为 A 到 H。每轮，未撤回的每张票把全部 weight 投给 ranking 中首个仍在场的人；
无人可选则本轮耗尽。过半（严格超过本轮未耗尽权重的一半）或仅剩一人即当选，立即结束。
其余情况下淘汰本轮得票权重最小者。平手就逆序逐轮比较历史得票，先遇到较低票的出局；
到第一轮仍平手则字母较大的出局。每轮只淘汰一人。"""
    return (
        "汇总 polls/ 内全部票并按 rules.md 逐轮复核。每个 voter 只保留最大 rev，若 cancel=1 即撤回整票。"
        "输出 withdrawn 为撤回人数，winner 为当选字母，rounds 按轮次记录 [在场人到得票权重的对象,耗尽权重,出局字母]。"
        "票为零的在场人也要列，结束轮的出局字母写 null。",
        ws,
        {"withdrawn": void, "winner": win, "rounds": rounds},
    )


def lineage(rng):
    """服务链的重试、失效传播与关键路径归因。"""
    spans, paths, dropped, hotspots = [], [], [], Counter()
    for i in range(360):
        trace = f"R{i:03}"
        graph = {}
        for j in range(32):
            node = f"N{j:02}"
            deps = sorted(rng.sample(list(graph), min(j, rng.randint(1, 3))))
            for attempt in range(1, rng.randint(2, 4)):
                duration = rng.randint(1, 30)
                status = "error" if rng.randrange(48) == 0 else "ok"
                spans.append([trace, node, attempt, "|".join(deps), duration, status])
            if status != "ok" or any(graph[d] is None for d in deps):
                graph[node] = None
            else:
                cost, chain = min((graph[d] for d in deps), key=lambda x: (-x[0], x[1]), default=(0, []))
                graph[node] = (cost + duration, chain + [node])
        if graph["N31"] is None:
            dropped.append(trace)
        else:
            total, chain = graph["N31"]
            paths.append([trace, total, chain])
            hotspots.update(chain[:-1])
    top = sorted(paths, key=lambda x: (-x[1], x[0]))[:8]
    ws = shards(rng, "regions", "trace node attempt needs ms status", spans, 24)
    ws[
        "protocol/graph.md"
    ] = """每个 trace 彼此独立。每个 node 的多次运行只用最大 attempt（数字），即使失败也取它。
needs 为直接前置节点，以 | 分隔，空串表示没有前置。节点 status 非 ok 或其任意直接前置不可用时，该节点不可用。
只关心 N31，不在其上游的失败不影响交付。"""
    ws[
        "protocol/metrics.md"
    ] = """可用节点的完成时刻是自己的 ms 加上直接前置中最晚完成时刻，无前置时从 0 开始。
每条关键路径从无前置节点开始，沿依赖方向到目标。若多条路径同时最慢，按整条节点名列表的字典序取最小者。
热点频数按所有交付成功的 trace 的所选关键路径统计，去掉终点，但保留起点。"""
    return (
        "按 protocol/ 的两份规范复盘 regions/ 中拆散的作业轨迹。输出 blocked 为不能交付的 trace 升序列表，"
        "slow 为交付成功者中最慢的 8 条 [trace,N31 完成时刻,关键路径节点列表]，按完成时刻降序再按 trace 升序，"
        "hits 为热点节点到频数的映射（只列正数），total_ms 为所有成功 trace 的 N31 完成时刻之和。",
        ws,
        {"blocked": dropped, "slow": top, "hits": dict(hotspots), "total_ms": sum(p[1] for p in paths)},
    )


def restore(rng):
    """从检查点和乱序日志复原状态，嵌套事务回滚。"""
    base = {f"K{i:03}": rng.randrange(100) for i in range(180)}
    keys = list(base)
    history = [dict(base)]
    rows, rejected = [], []
    for seq in range(15000):
        x, y = rng.sample(keys, 2)
        n = rng.randint(1, 70)
        op = rng.choice(["add", "move", "move", "take", "open", "close", "abort"])
        if seq <= 1999:
            rows.append([seq, op, x, y, n])
            continue
        if op == "open":
            history.append(history[-1].copy())
        elif op in ("close", "abort"):
            if len(history) == 1:
                rejected.append(seq)
            else:
                child = history.pop()
                if op == "close":
                    history[-1] = child
        elif op == "add":
            history[-1][x] += n
        elif history[-1][x] < n:
            rejected.append(seq)
        else:
            history[-1][x] -= n
            if op == "move":
                history[-1][y] += n
        rows.append([seq, op, x, y, n])
    final = history[0]
    # 崩溃前内层已提交，外层尚未提交，恢复时两笔应同时丢弃。
    for step, op in enumerate(("open", "add", "open", "add", "close"), 15000):
        rows.append([step, op, keys[0], keys[1], 33])
    ws = shards(rng, "segments", "seq op x y n", rows + rng.sample(rows, 900), 24)
    ws["state/base.json"] = compact({"through": 1999, "balances": base})
    ws[
        "state/readme.md"
    ] = """快照含 through 当步，权威状态无未结事务。只重放更晚的日志，seq 全局按数值递增，重复导出仅处理一次。
open 基于当前状态打开子事务。close 将最内层事务提交给父层，abort 丢弃最内层。外层回滚也撤销内部已提交的改动。
没有打开的事务时 close 或 abort 均拒绝。日志结束时所有未结层全部丢弃。"""
    ws["events.md"] = """add 给 x 加 n；take 从 x 扣 n；move 从 x 转 n 给 y。扣减前余额不足就拒绝整条操作。
拒绝的事件无状态变化，但审计记录永久保留，即使随后撤销事务也保留。仅 move 使用 y，事务控制不使用 x、y、n。"""
    return (
        "依据 state/ 中的快照与恢复说明、events.md 和 segments/ 下所有日志修复账册。"
        "输出 balance 为所有键的最终余额对象，count 为重放中被拒事件总数，"
        "last 为最后 20 个被拒事件的 seq（升序），open 为丢弃未结层前仍打开的事务数。",
        ws,
        {"balance": final, "count": len(rejected), "last": rejected[-20:], "open": len(history)},
    )


def policy(rng):
    """时态规则与最小依据。"""
    rules, cases, decisions, counts = [], [], {}, Counter()
    for i in range(480):
        site = rng.choice(["*", "*", "E", "W", "S", "N"])
        product = rng.choice(["*", "B", "C", "D"])
        start = rng.randrange(90)
        rules.append(
            [
                f"P{i:03}",
                site,
                product,
                start,
                start + rng.randint(3, 20),
                start + rng.randint(-8, 9),
                rng.choice(["draft", "live", "live"]),
                rng.randint(1, 4),
                rng.choice(["ok", "hold", "deny"]),
            ]
        )
    for i in range(180):
        cid, s, p, d = f"Q{i:03}", rng.choice("EWSN"), rng.choice("BCD"), rng.randrange(100)
        view = d + rng.randrange(7)
        cases.append([cid, s, p, d, view])
        eligible = [
            r
            for r in rules
            if r[1] in (s, "*") and r[2] in (p, "*") and r[3] <= d < r[4] and r[5] <= view and r[6] == "live"
        ]
        if eligible:
            chosen = min(eligible, key=lambda r: (-r[7], r[1] == "*", r[2] == "*", -r[5], r[0]))
            verdict, citation = chosen[8], chosen[0]
        else:
            verdict, citation = "review", None
        decisions[cid] = [verdict, citation]
        counts[verdict] += 1
    ws = shards(rng, "bulletins", "id site product start end published state rank action", rules, 8)
    ws["requests.csv"] = csv_text("case site product day asof", cases)
    ws[
        "manual/edition1.md"
    ] = """规则对 site 和 product 分别精确匹配，* 匹配全部。有效期 start <= day < end，使用业务日 day。
只看 state 为 live 的正式公告，且 published 不晚于 day。有效规则按 published 最新优先，再按 rank 大者优先，仍平则取 id 最小。
无匹配送 review，无引用。"""
    ws[
        "manual/edition2.md"
    ] = """本版替代第一版的可见性和排序两条，其余继承。将 published 上限改为每笔 asof（含该日），允许追溯。
依次优先取 rank 大、site 精确、product 精确、published 晚、id 字典序小的规则。仅返回该条的 action 和 id。"""
    ws["manual/proposal.md"] = "讨论稿，尚未生效。建议产品匹配排在站点之前，未命中直接放行。"
    return (
        "用 manual/ 中已生效的最新手册核验 requests.csv 的每笔申请。公告分散在 bulletins/ 中。"
        "输出 decisions 为 case 到 [处理动作,引用公告 id 或 null] 的映射。"
        "counts 为动作到次数的映射（仅正数）。请按申请当时可见的依据作答。",
        ws,
        {"decisions": decisions, "counts": dict(counts)},
    )


def lab(rng):
    """测量单位、仪器漂移、有效样本和确切舍入。"""
    from fractions import Fraction

    specs = [[f"S{i}", i * 25, i * 25 + 24, rng.randint(-50, 50), rng.randint(900, 1100)] for i in range(4)]
    specs.append(["S4", 0, 99, 0, 1000])
    samples, checks, invalid = [], {}, Counter()
    for i in range(140):
        batch = f"B{i:03}"
        readings = []
        # 边界批次分别覆盖先判定后取整和正中取偶。
        for j in range(4 if i < 2 else rng.randint(4, 11)):
            sensor, low, high, bias, gain = rng.choice(specs)
            day = rng.randint(low - 3, high + 3)
            unit = rng.choice(["mV", "uV"])
            raw = rng.randint(1, 9) if unit == "mV" else rng.randint(900, 9300)
            flag = rng.choice(["ok"] * 8 + ["drift"])
            if i < 2:
                sensor, low, high, bias, gain = specs[-1]
                day, unit, raw, flag = 99, "uV", 3498 + j + i, "ok"
            samples.append([batch, j, sensor, day, raw, unit, flag])
            if flag != "ok":
                invalid["flag"] += 1
            elif not low <= day <= high:
                invalid["date"] += 1
            else:
                readings.append(Fraction(((raw * 1000 if unit == "mV" else raw) - bias) * gain, 1000))
        readings.sort()
        n = len(readings)
        if n < 4:
            checks[batch] = [n, None, "repeat"]
        else:
            avg = sum(readings[1:-1]) / (n - 2)
            checks[batch] = [n, round(avg), "pass" if 3500 <= avg <= 6500 else "check"]
    ws = shards(rng, "samples", "batch position sensor day raw unit flag", samples, 8)
    ws["instruments.csv"] = csv_text("sensor first last offset factor", specs)
    ws[
        "protocol.md"
    ] = """先拒绝非 ok 的 flag（原因 flag），再检查 day 是否在该 sensor 的 first 至 last 之间，含首尾，过期或过早均记 date。
将 raw 换算成微伏（uV），再减 offset，乘 factor/1000 得到修正值。每批有效样本不足 4 个则状态 repeat、均值 null。
其余批次仅删除一个最大值和一个最小值（相等也各删一个），求剩余样本的算术平均数。
按未舍入均值判断，3500 至 6500 微伏之间含两端记 pass，其他记 check。最后将均值取最近整数，正中间取偶数。"""
    return (
        "按 protocol.md 和 instruments.csv 审核 samples/ 中的仪器读数。输出 checks 为每个 batch 到"
        " [剔除极值之前的有效数,取整均值,状态] 的映射，invalid 为拒绝原因到样本数的映射（仅正数），"
        "retest 为所有需要 repeat 的批号的字典升序列表。",
        ws,
        {
            "checks": checks,
            "invalid": dict(invalid),
            "retest": [b for b, x in checks.items() if x[2] == "repeat"],
        },
    )


GROUPS = [
    ("pipe-batch", "日常办公", (freight, stock, sla, election)),
    ("long-evidence", "长任务注意力", (lineage, restore)),
    ("know-case", "知识", (policy, lab)),
]


def generate(root, seed=SEED):
    for prefix, dim, funcs in GROUPS:
        for f in funcs:
            cluster = f"{prefix}-{f.__name__}"
            tid = f"{cluster}-{seed}"
            prompt, ws, result = f(random.Random(f"{seed}/{cluster}"))
            task = {
                "task_id": tid,
                "role": "suite",
                "batch": "agent_v2",
                "cluster": cluster,
                "dimension": dim,
                "license": "自建（CC0）",
                "source": "自建跨文件分析",
                "source_id": f"{cluster}#{seed}",
                "stratum": f.__name__,
                "grader": "self_json_strict",
                "timeout_s": 1800,
                "prompt": prompt
                + " 请写入当前目录的 result.json，顶层只含上述字段，数值用 JSON 数字，保留字符串编号的前导零。CSV 文件均为带 BOM 的 UTF-8。",
            }
            folder = root / tid
            folder.mkdir()
            files = {
                "task.json": json.dumps(task, ensure_ascii=False, indent=1) + "\n",
                "hidden/expected.json": compact({"file": "result.json", "json": result}),
            }
            files.update({"workspace/" + k: v for k, v in ws.items()})
            for path, content in files.items():
                out = folder / path
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(content.encode("utf-8"))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True, help="新建的独立目录")
    ap.add_argument("--seed", type=int, default=SEED)
    a = ap.parse_args()
    if a.seed < 0 or a.out.exists():
        ap.error("请给出非负种子和不存在的输出路径")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
    import answers

    a.out.mkdir(parents=True)
    generate(a.out, a.seed)
    answers.pack(str(a.out))
    ids = sorted(t.parent.name for t in a.out.glob("*/task.json"))
    (a.out / "suite.json").write_text(compact({"name": f"rotation-{a.seed}", "task_ids": ids}), encoding="utf-8")
