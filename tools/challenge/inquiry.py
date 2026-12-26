"""Conflicting oral histories. The direction of a statement is semantic, not its word order."""

from itertools import combinations

from . import table

EARLY = """甲到站的时候，乙还在路上。
甲还没到乙就到了？我的记录恰好相反。
甲比乙来得早，这一点我后来没改口。
看着甲入站，我才去拍的乙入站那一幕。
甲怎么可能晚于乙？我敢断定那顺序写反了，应该把甲排在前面。
甲已经到了。过了好一会，才轮到乙。
甲在乙之后进站的说法我得纠正，两次进站的先后恰好颠倒。
甲一过线我就去等乙，等来的正是它的首次到站。
甲和乙若按到站时间倒排，先写乙。
甲乙这两列中，第二个到站的叫乙。
甲到了以后，乙才到，我说的是实际到站时间。
甲到的那一刻，乙尚未到，我核过钟。
甲没有赶在乙前面？别信。我只认甲先到。
甲与乙的到站先后我记得。前者赢了这场赛跑。
甲抵达不晚于乙，两次到站时刻不会重合。
甲的到站记录要往乙那条的上方挪，表是按到站从早往晚排的。
甲就是我讲的早到的那一列，迟些到的才叫乙。
甲的进站时间减掉乙的进站时间，是个负数。
甲到站时，我还不知道乙几点来，后来等到它到站才记下时间。
甲乙都已到站时才开会。最后到的那列不是甲。
甲到站不久广播就响了，广播响过后乙才到。
甲的票根被弄混了；若只论先后，乙见到的到站钟点更晚。
甲比乙晚到这一条我撤回，改成乙比甲晚。
甲和乙先到的那个，我听清名字了，是甲。
甲和乙的到站照我从新往旧看，头一张是后者。
甲到站以后轮到哪一列我忘了，反正乙比甲靠后。
甲乙两次到站之间我吃完了饭。饭前到的是甲。
甲在先，乙在后。这是到站事实，开车顺序另算。
甲乙中先进入车站的并非后者，我一直在场。
甲到达时我已在站台，等到乙也进站后我才走。乙来得较迟。""".splitlines()

LATE = """甲进站那会儿乙早已到了。
甲说自己先到。我查了到站表，是乙先到。
甲与乙若按实际进站的时刻由晚到早排列，甲在首位。
甲到得不比乙早。两列抵达的时间并不相同。
甲到站之前，我就已拍完乙到站的照片。
甲来得可真慢，等它到站时，乙已经进站很久了。
甲早到而乙晚到的记载错了，把两个名字交换才对。
甲与乙到站的间隔是多久我不清楚，但排在前面的是后者。
甲还在等进站信号时，乙已停在站里了。
甲和乙到站时刻相减，拿前者减后者，差为正。
甲没能赶在乙前面到站。
甲的到达不会迟于乙？我可以肯定，它确实迟于乙。
甲来以前乙就来了，我只说到站。
甲是两列里后进站的那列。另一列叫乙。
甲乙的进站照片从旧到新依次贴，第二张得贴甲的。
甲和乙的到站顺序从早往晚写，得把这两个名字倒一下。
甲到得早是指昨天。今天这趟是乙先到，和昨天正好相反。
甲到站记录上方应当是乙那一条。最早到站的在上面。
甲的到站落在午后，乙抵达时午钟还没响。
甲到站我没在。乙进站后我才走，走时甲还没到。
甲乙这两列，先到站的那一列肯定不是甲。
甲乙各拍一张进站照，后者的拍摄时刻更早。
甲最先到站是旧稿的笔误，前头还有乙呢。
甲到得晚于乙这个结论，我查了三回也没有推翻。
甲排在乙前面是按车号。要按到站的先后，两者得换位。
甲到达之前有一趟车也进了站。那就是乙。
甲与乙，晚到的是前者。我在此更正先前的说法。
甲乙中第二个到站的不是后者。
甲那张到站单记的时刻要比乙的大，时钟都正常。
甲没来之前，我已目送乙进站。""".splitlines()

UNKNOWN = """甲和乙哪列先到我也说不清，票上只有发车时刻。
甲也好，乙也好，我都没看见它们进站，不谈先后。
甲可能在乙之前，也可能在它之后。我不能确定。
甲的计划到站早于乙，实际情况我不掌握。
甲的进站照先贴，乙的后贴，贴的顺序与车次实际到达的先后没有关系。
甲到站以后乙才走。乙进站时我没在，先到的是谁不清楚。
甲的车号小于乙。关于到站时间我没有信息。
甲和乙都到了我才进站，谁先来我没打听。
甲和乙昨天先来的是后者。今天的先后我忘记了。
甲先到？乙先到？我不敢给你答案。
甲先于乙到站只是猜的，这句话不算，先后我不知道。
甲到的时候乙在不在，我没留意。
甲发车比乙迟，到站先后没有记录。
甲比乙先到是我上次的说法，这次我撤回，不再作判断。
甲昨天先到，乙明天预计早到，今天没人告诉我。
甲和乙都在午后抵达，具体谁先到站不能确定。""".splitlines()


def best_order(names, reports):
    # Charge all violated pairwise observations when removing the first train.
    n = len(names)
    penalty = [[0] * n for _ in names]
    for _, a, b, w in reports:
        penalty[b][a] += w
    dp = [(0, 1, ())]
    for mask in range(1, 1 << n):
        members = [i for i in range(n) if mask & 1 << i]
        best, count, seq = 10**9, 0, None
        for i in members:
            cost, ways, tail = dp[mask ^ (1 << i)]
            cost += sum(penalty[i][j] for j in members)
            if cost < best:
                best, count, seq = cost, ways, (i,) + tail
            elif cost == best:
                count += ways  # first optimal choice in sorted order wins
        dp.append((best, count, seq))
    loss, ways, seq = dp[-1]
    pos = {x: i for i, x in enumerate(seq)}
    broken = sorted(rid for rid, a, b, _ in reports if pos[a] > pos[b])
    return [loss, ways, [names[i] for i in seq], broken]


def inquiry(rng):
    """Day tickets, transcribed separately from the editorial log."""
    prompt = """为地方交通口述史整理当天列车到站顺序。每个站是独立的一天，站内列车各到站一次且到站时刻两两不同。列车表.csv 给出站号和车名。按以下两次截稿，分别独立复原全部车次的先后。
卷宗下的访谈记录每行一则，依次是站号、采访号、版次、入库日、权重、原话，以竖线分隔。入库日不晚于截稿日的版本中，每个采访号只采信版次最大的那一版，版次从 1 起且不重复。新版全部取代旧版，即使改口为不确定也不能沿用旧结论。
仅采纳受访者最终明确断定的当日实际到站先后。车名在书名号内。进站、抵达与到站在这里指同一时刻，钟表记录按同日同一时区。只给发车、计划、昨天、猜测或明确撤回而不另下结论的，无先后主张，不参与计分。每则只比较两列车，同一则中的解释或改口不重复计。不得从车名或卷内顺序推断。
一个完整排列的损失为所有与该排列相反的有效主张的权重之和。请求最小损失、达到它的不同完整排列个数、其中按车名 Unicode 码点逐项比较最小的排列，以及与这个选定排列冲突的全部有效采访号（字符串升序，不能把别的并列排列的冲突也合进来）。
请交付 result.json，顶层恰有各站号，每站为数组，先写第 30 日、再写第 60 日的结果。每次结果为 [最小损失,排列数,车名数组,冲突采访号数组]。车名不带书名号，数值用整数。"""
    pool = [
        a + b
        for a in "松远清花江石山雨北南溪云烟月白新平柳"
        for b in "园浦川湾泉林亭桥台门岗洲岭河湖岸岚浦渡"
        if b != a
    ]
    pool = sorted(set(pool))
    trains = []
    docs = []
    answer = {}
    tickets = rng.sample(range(10000, 99999), 10000)
    phrases = [(p, d) for d, group in enumerate((EARLY, LATE, UNKNOWN)) for p in group]
    for station in range(14):
        sid = f"R{station + 1:02}"
        names = sorted(rng.sample(pool, 12))
        trains.extend((sid, name) for name in names)
        snapshots = {30: [], 60: []}
        for a, b in combinations(range(12), 2):
            for _ in range(3):
                rid = f"V{tickets.pop()}"
                versions = []
                for version in range(1, rng.choice([2, 2, 2, 3, 3, 4])):
                    x, y = (a, b) if rng.randrange(2) else (b, a)
                    day = rng.randint(1, 24) if version == 1 else rng.randint(8, 70)
                    weight = rng.randint(1, 5)
                    phrase, kind = rng.choice(phrases)
                    text = phrase.replace("甲", f"《{names[x]}》").replace(
                        "乙", f"《{names[y]}》"
                    )
                    docs.append(f"{sid}|{rid}|{version}|{day}|{weight}|{text}")
                    pair = ((x, y), (y, x), None)[kind]
                    versions.append((day, weight, pair))
                for cut, claims in snapshots.items():
                    for day, w, pair in reversed(versions):
                        if day <= cut:
                            if pair:
                                claims.append((rid, *pair, w))
                            break
        answer[sid] = [best_order(names, claims) for claims in snapshots.values()]
    rng.shuffle(docs)
    files = {"列车表.csv": table("站号 车名", trains)}
    for i in range(32):
        files[f"卷宗/抄件{i + 1:02}.txt"] = "\n".join(docs[i::32]) + "\n"
    return prompt, files, answer
