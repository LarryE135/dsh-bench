"""Rebuild a common event stream from independently missing camera cues."""

import heapq
from itertools import combinations

from . import compact


def pair_costs(x, y):
    """Remaining disagreement of two recorders, given the last nonempty column."""
    a, b = len(x), len(y)
    dp = [[None] * (b + 1) for _ in range(a + 1)]
    huge = 10**9
    for i in range(a, -1, -1):
        for j in range(b, -1, -1):
            if i == a and j == b:
                dp[i][j] = (0, 0, 0)
                continue
            p = dp[i + 1][j][1] if i < a else huge
            q = dp[i][j + 1][2] if j < b else huge
            r = dp[i + 1][j + 1][0] + 5 * (x[i] != y[j]) if i < a and j < b else huge
            dp[i][j] = (
                min(p + 4, q + 4, r),
                min(p + 1, q + 4, r),
                min(p + 4, q + 1, r),
            )
    return dp


def align(streams):
    """A* with a consistent sum-of-pairs bound. Break queue ties by consumed length
    so that even zero-cost parents contribute before a child is finalized.
    """
    k = len(streams)
    pairs = list(combinations(range(k), 2))
    costs = [pair_costs(streams[i], streams[j]) for i, j in pairs]
    goal = tuple(map(len, streams))
    start = ((0,) * k, bytes(len(pairs)))
    masks = []
    for mask in range(1, 1 << k):
        take = tuple((mask >> i) & 1 for i in range(k))
        # 0 match, 1 take i only, 2 take j only, 3 keep history
        modes = [(3, 1, 2, 0)[take[i] + 2 * take[j]] for i, j in pairs]
        masks.append((mask, take, modes))
    # state -> minimal prefix cost, number, canonical path, intersection of columns
    dist = {start: (0, 1, (), frozenset())}
    heap = [(sum(c[0][0][0] for c in costs), 0, 0, start)]
    best = None
    ways = 0
    while heap:
        bound, used, g, key = heapq.heappop(heap)
        if best is not None and bound > best:
            break
        pos, prev = key
        cost, n, path, fixed = dist[key]
        if g != cost:
            continue
        if pos == goal:
            if best is None:
                best, seq, common = g, path, fixed
            ways += n
            seq = min(seq, path)
            common &= fixed
            continue
        for mask, take, modes in masks:
            nxt = tuple(a + b for a, b in zip(pos, take))
            if any(a > b for a, b in zip(nxt, goal)):
                continue
            loss, estimate = g, 0
            history = bytearray(prev)
            for m, (i, j) in enumerate(pairs):
                mode = modes[m]
                if mode != 3:
                    history[m] = mode
                    if mode:
                        loss += 1 if mode == prev[m] else 4
                    elif streams[i][pos[i]] != streams[j][pos[j]]:
                        loss += 5
                estimate += costs[m][nxt[i]][nxt[j]][history[m]]
            state = (nxt, bytes(history))
            old = dist.get(state)
            if old and loss > old[0]:
                continue
            # A column is identified only by the source records taken, not the gaps.
            col = tuple(x if t else 0 for x, t in zip(nxt, take))
            path2 = path + (mask,)
            fixed2 = fixed | {col}
            if old and loss == old[0]:
                dist[state] = (loss, n + old[1], min(path2, old[2]), fixed2 & old[3])
            else:
                dist[state] = (loss, n, path2, fixed2)
                heapq.heappush(heap, (loss + estimate, used + sum(take), loss, state))
    return [best, ways, list(seq), sorted(map(list, common))]


def weave(rng):
    prompt = """放映站的多台提示机分别录下同一台演出的灯光口令。每个场次的各路记录都在 cues.json，按机器顺序给出，字符串的每个大写字母是一次口令。可能漏记、重复或误记。请在保持每路顺序的前提下做全局合并。
一次合并产生一串非空列。每列用正整数掩码表示，最低位对应第一路，依次类推。置 1 的路在此列各取走下一个字母，其余路留空。不可越界，最后各路恰好取尽，不限制总列数。
每一对不同机器分别计损失，先从全局列序列中删除这两路都空的列。余下每列若都有字母，相同加 0，不同加 5。只有一边有字母时，若在这对机器删列后的前一列也是同一边单独有字母，加 1；其他情况（含开头或更换空边）加 4。所有无序机器对的损失相加，求全局最小值。
为每场交付 [最小损失,最优方案总数,代表方案,固定列清单]。不同掩码序列为不同方案，不取模。代表方案取全部最优方案中按整数序列字典序最小者，直接写掩码数组。对于固定列，将每列表示为按机器顺序排列的原始记录位置数组，本列取到的字母在自己原串中从 1 开始编号，空路一律写 0。一个位置数组在所有最优方案中都出现（不必在同一列号）才算固定列。列出全部这样的数组，按整数数组字典序升序排好。所有数字用 JSON 整数。
写入 result.json，顶层恰为 cues.json 中各场次号到上述四项数组的映射。"""
    cases = {
        "R01": ["AABA", "ABA", "AA", "BAA"],
        "R02": ["CD", "D", "ABCD", "AC", "BD"],
    }
    for i in range(3, 11):
        k = 5 if i % 2 else 6
        core = "".join(rng.choice("AABCDEF") for _ in range(i * 7))
        core = core[:9] + "BBBCBBB" + core[9:]
        logs = []
        for j in range(k):
            stream = list(core)
            for _ in range(2):
                p = rng.randrange(len(stream) - 3)
                del stream[p : p + rng.randint(1, 3)]
            stream.insert(rng.randrange(len(stream)), rng.choice("ABCD"))
            stream[rng.randrange(len(stream))] = rng.choice("ADEF")
            logs.append("".join(stream))
        cases[f"R{i:02}"] = logs
    # Independent repeated cues give far more paths than can be enumerated.
    cases["R11"] = ["GAABCD" * 36, "GABCD" * 36, "GAABCD" * 36, "GABCD" * 36]
    cases["R12"] = ["AFEF", "ABCDEF", "ABFEF", "ABCFF", "AACDEF", "ABEF"]
    return (
        prompt,
        {"cues.json": compact(cases)},
        {key: align(s) for key, s in cases.items()},
    )
