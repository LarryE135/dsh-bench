"""Editorial correspondence. Interpretations below are in physical catalogue coordinates."""

from . import table


TITLES = ["潮生", "渡船", "青瓦", "南窗", "霜野", "归鸟"]
USES = "教展宣存"
SITES = "港山"
ALL = set(range(30))


def group(reels="ABCDEF", positions="12345"):
    return {5 * (ord(r) - 65) + int(p) - 1 for r in reels for p in positions}


def clearance(rng):
    ids = [f"P{i:02}" for i in range(1, 31)]
    rng.shuffle(ids)
    audio = group("ABCF", "135") | group("DE", "24")
    insert = group("ABDE", "34") | group("CF", "12")
    rows = [[ids[n], "ABCDEF"[n // 5], TITLES[n // 5], n % 5 + 1,
             "带声" if n in audio else "默片", "借件" if n in insert else "馆藏"] for n in range(30)]
    rng.shuffle(rows)
    workspace = {"底册.csv": table("编号 卷 卷名 槽 配音 来源", rows)}
    workspace["执行细则.md"] = """一次行动由一个片号、一个场地和一种用途组成。港为港馆，山为山馆。教、展、宣、存分别指教学、公开展出、宣传、留存。没有任何行动天然获准。每项都要文字和画面两方许可，带声片还要录音方同意，默片不看录音。
每封函只管抬头所列的一方。文字、画面、录音各自的本部有全权。三个驻港代办处只可决定港馆的教学和展出，三个驻山代办处只可决定山馆的教学和展出。顾问处没有决定权。越权部分忽略，有权部分照用。
逐方逐项由仍有效且有权的最后一条明确决定覆盖先前决定，函号越大越晚。允许记 +，禁止记 -，明确暂缓记 ?。没提及、排除在本函范围之外、交给别人、沿用旧处理均不改变此前结论。只许某些用途表示允许所列并禁止范围内其余用途。仅就某用途作答不涉及其他用途。撤销某函的效力要回溯剔除对应决定，撤函通知自身不提供决定。以本次收到的所有有效材料为准。
片段顺序看槽号，由小到大。卷序为 A 到 F，从前向后或从左往右都按正序。倒数从末槽开始。首尾含两端，“之间”不含两端。借件和馆藏互斥。没点场地就是两馆，没点卷就是所有卷。函内后句优先，同函各句有效范围独立。三方有一家禁止即禁，其次有任何应查方无决定或暂缓则待定，其余才放行。
"""
    edits = []

    def letter(signer, text, *rules):
        no = len(edits) + 1
        edits.append((signer, rules))
        workspace[f"函袋/{no:02}.txt"] = f"第{no:02}号　{signer}\n{text}\n"

    def rule(mark, items=ALL, uses=USES, sites=SITES):
        return mark, items, uses, sites

    letter("文字本部", "馆藏件两地四用都同意。借件我们先只答复留存，也同意。",
           rule("+", ALL - insert), rule("+", insert, "存"))
    letter("画面本部", "除《南窗》整卷不作答复外，各卷均只许教学、展出及留存。",
           rule("+", group("ABCEF"), "教展存"), rule("-", group("ABCEF"), "宣"))
    letter("录音本部", "《潮生》至《霜野》一并放行，不限用途。最后一卷只谈宣传，明确不同意。",
           rule("+", group("ABCDE")), rule("-", group("F"), "宣"))
    letter("文字驻山", "所有借件在两馆均可教学、宣传。展出也行，唯《归鸟》不在这句之列。",
           rule("+", insert, "教宣"), rule("+", insert - group("F"), "展"))
    letter("画面驻港", "两地《南窗》的头两格与从右往左数第二格可教可展，也准入库留存。",
           rule("+", group("D", "124"), "教展存"))
    letter("录音驻山", "每卷倒排，先遇到的两格暂缓教学。只按槽数，不跳过无声格。",
           rule("?", group(positions="45"), "教"))
    letter("画面顾问", "同意两馆拿全部借件做宣传。", rule("+", insert, "宣"))
    letter("文字本部", "《渡船》《归鸟》中的借件，凡是无声的，山馆四用暂缓。港馆对同一批只许展出。",
           rule("?", group("BF") & insert - audio, USES, "山"),
           rule("+", group("BF") & insert - audio, "展", "港"),
           rule("-", group("BF") & insert - audio, "教宣存", "港"))
    letter("画面本部", "《青瓦》和《霜野》各取第二格与末格之间的片段，借件除外。两馆可宣传，展出则不准。",
           rule("+", group("CE", "34") - insert, "宣"), rule("-", group("CE", "34") - insert, "展"))
    letter("录音本部", "最后一卷两馆都准教学、展出、留存。展出许可不含港馆末格，那一项仍待定。",
           rule("+", group("F"), "教展存"), rule("?", group("F", "5"), "展", "港"))
    letter("文字驻港", "第一卷和第四卷的第三、第四格，两馆只许展出。余卷借件不论来自哪里可用于两馆教学。",
           rule("+", group("AD", "34"), "展"), rule("-", group("AD", "34"), "教宣存"),
           rule("+", insert - group("AD"), "教"))
    letter("画面本部", "从《归鸟》往前翻到《南窗》为止，这几卷借来的片段均可留存，山馆也可展出。两头的卷都算。",
           rule("+", group("DEF") & insert, "存"), rule("+", group("DEF") & insert, "展", "山"))
    letter("录音驻港", "《青瓦》《潮生》除首尾之外一概禁止展出、留存。教学留待原函处理。",
           rule("-", group("CA", "234"), "展存"))
    letter("文字本部", "两馆所有借件的宣传先不定。另就山馆，《南窗》及其后一卷中位于正中的片段，四种均准。",
           rule("?", insert, "宣"), rule("+", group("DE", "3"), USES, "山"))
    letter("画面驻山", "各卷从后往前写，排在第二个之后的都可以教学。展出另议，明确暂缓的仅是每卷第二槽。",
           rule("+", group(positions="123"), "教"), rule("?", group(positions="2"), "展"))
    letter("录音本部", "每卷按槽号从小到大找有声片，第二件港馆宣传和展出均准。没有第二件就略过该卷。",
           rule("+", {sorted(group(r) & audio)[1] for r in "ABCDEF"}, "宣展", "港"))
    letter("文字本部", "《青瓦》和紧挨它的前后两卷，剔除每卷首尾两格，山馆展出均不同意，唯有借件沿用旧函。",
           rule("-", group("BCD", "234") - insert, "展", "山"))
    letter("画面本部", "借件不论有声与否，港馆可以宣传。后一半的卷，港馆不要把有声借件拿去宣传。",
           rule("+", insert, "宣", "港"), rule("-", group("DEF") & insert & audio, "宣", "港"))
    letter("录音驻山", "从前向后数，把全册的有声借件单列，前两件与末一件教学、展出均暂缓。",
           rule("?", set(sorted(audio & insert)[:2] + sorted(audio & insert)[-1:]), "教展"))
    letter("画面本部", "《南窗》卷，左右各留一格不议，其间只许教学。中间那格的展出决定除外，沿用先前处理。",
           rule("+", group("D", "234"), "教"), rule("-", group("D", "234"), "宣存"),
           rule("-", group("D", "24"), "展"))
    letter("文字本部", "两馆借来的片段若配了音，教学、展出都可。宣传仅同意其中在各卷第三槽的，其余借件的宣传这次不表态。",
           rule("+", insert & audio, "教展"), rule("+", insert & audio & group(positions="3"), "宣"))
    letter("录音本部", "港馆的《渡船》及山馆的《霜野》，由右往左先碰到的有声片只许留存。",
           rule("+", group("B", "5"), "存", "港"), rule("-", group("B", "5"), "教展宣", "港"),
           rule("+", group("E", "4"), "存", "山"), rule("-", group("E", "4"), "教展宣", "山"))
    letter("画面驻港", "末卷奇数槽的教学暂停待定，连同宣传也暂缓。另，第一槽教学改准。两句均只指末卷。",
           rule("?", group("F", "135"), "教宣"), rule("+", group("F", "1"), "教"))
    letter("文字顾问", "所有馆藏的教学都暂停。", rule("?", ALL - insert, "教"))

    prompt = """为数字放映季复核两馆放行底稿。读底册、执行细则和所有函件，写 draft.json，保留工作文件。顶层按底册编号给出 30 个数组。每个数组恰八项，依次为港教、港展、港宣、港存、山教、山展、山宣、山存。
每项为 [结论,文字依据,画面依据,录音依据]，结论用整数，放行 1，待定 0，禁止 -1。依据取作出最后有效决定的函。每个依据为符号紧接两位函号的字符串，例如 +03、-08、?12。应查但从未获有效决定写 ?00，免查写 #00。即使已知禁止也要写齐各方依据。不要加其他字段。"""
    revision = """联席会送来签章确认的纠正件，对原资料作以下调整。保留 draft.json 原样，另交 result.json，仍逐片写全八项，每片的数组末尾追加第九项。第九项为结论发生变化的项次升序数组，项次从 1 到 8，依据变而结论不变不计。基线按原资料的正确结论。
纠正件甲撤去第 20 号函关于展出的全部决定，并撤去第 14 号函涉及《霜野》的全部决定。第 16 号函撤去港馆展出部分，唯《青瓦》整卷保留。其他决定不受影响。
纠正件乙撤销第 21 号函对《渡船》的一切效力。第 18 号函中针对后一半卷的禁令撤去，保留前一句。第 11 号函署名应为文字驻山，按原号重算。
新到第 25 号函由画面本部发来。就山馆而言，借件中每卷槽号较大的那件同意教学和宣传，其余照旧。第 26 号函为录音驻港，称两馆每卷第一件带声片只许教学。第 27 号函由文字本部发来，港馆馆藏留存暂缓，唯前两卷不变。"""
    before = resolve(ids, audio, edits)
    corrected = list(edits)
    corrected[19] = ("画面本部", edits[19][1][:2])
    corrected[13] = ("文字本部", tuple((m, xs - group("E"), u, s) for m, xs, u, s in edits[13][1]))
    seconds = edits[15][1][0][1]
    corrected[15] = ("录音本部", [rule("+", seconds, "宣", "港"),
                                    rule("+", seconds & group("C"), "展", "港")])
    corrected[20] = ("文字本部", tuple((m, xs - group("B"), u, s) for m, xs, u, s in edits[20][1]))
    corrected[17] = ("画面本部", edits[17][1][:1])
    corrected[10] = ("文字驻山", edits[10][1])
    first = {min(group(r) & audio) for r in "ABCDEF"}
    corrected.extend([
        ("画面本部", [rule("+", {max(group(r) & insert) for r in "ABCDEF"}, "教宣", "山")]),
        ("录音驻港", [rule("+", first, "教"), rule("-", first, "展宣存")]),
        ("文字本部", [rule("?", group("CDEF") - insert, "存", "港")]),
    ])
    after = resolve(ids, audio, corrected)
    for k, entries in after.items():
        entries.append([i for i, (old, new) in enumerate(zip(before[k], entries), 1) if old[0] != new[0]])
    return prompt, revision, workspace, {"draft": before, "revision": after}


def resolve(ids, audio, letters):
    book = {}
    for no, (signer, rules) in enumerate(letters, 1):
        for sign, works, actions, places in rules:
            for place in places:
                for act in actions:
                    if not (signer.endswith("本部") or (signer.endswith("驻" + place) and act in "教展")):
                        continue
                    for n in works:
                        book[n, place, act, signer[:2]] = f"{sign}{no:02}"
    result = {}
    for n, code in enumerate(ids):
        result[code] = []
        for place in SITES:
            for act in USES:
                refs = [book.get((n, place, act, part), "?00") for part in ("文字", "画面", "录音")]
                if n not in audio:
                    refs[-1] = "#00"
                marks = {r[0] for r in refs}
                result[code].append([-1 if "-" in marks else 0 if "?" in marks else 1, *refs])
    return result
