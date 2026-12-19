"""审计整改回归（corpus-fixes / task-7）：C-F01..C-F07 的数据级断言。

覆盖：
  C-F01 3 道主测 SSB 题的判分区域覆盖全部题面要求格；只填旧少数格的不完整答卷必须 fail；golden 仍 pass。
  C-F02 long-lb2-6719 金标与 player_data 对齐（下列选手中总金币最多 = player_4 → B）。
  C-F03 workspace 与答案桶内 golden.xlsx 无作者真名/本机路径/外链绝对路径；脱敏工具可清洗脏元数据且不改数据。
  C-F04 105-24 17 组真实员工姓名+工号已被确定性合成双射替换，input/golden 同步且判分仍正确。
  C-F05 6 道 long-needle-single 真值无 # production 标记、与干扰项无固定偏移；生成器可复现。
  C-F06 20 道 SSB 元数据规范（answer_sheet 非空、区域全引号）、题面与金标大小写/空白/表述一致。
  C-F07 office-self-organize 的 docx/jpg/pdf 是合法二进制，原字节移动可判 pass、空答/错答 fail。
  + 答案桶/manifest 一致性。
"""
import hashlib
import io
import json
import os
import random
import re
import shutil
import struct
import sys
import tempfile
import warnings
import zipfile
from pathlib import Path

import pytest

warnings.filterwarnings("ignore")

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
TOOLS = ROOT / "tools"
TASKS = ROOT / "tasks"
for p in (str(BENCH), str(TOOLS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import answers  # noqa: E402
import grade  # noqa: E402
import check_tasks  # noqa: E402
import strip_xlsx_meta  # noqa: E402
import gen_selfmade  # noqa: E402
import openpyxl  # noqa: E402


def bucket():
    z = answers._load(str(TASKS))
    assert z is not None, "缺少 tasks/_answers.bin"
    return z


def bucket_read(tid, rel):
    return bucket().read(f"{tid}/{rel}")


def task_json(tid):
    return json.loads((TASKS / tid / "task.json").read_text(encoding="utf-8"))


def load_wb(raw):
    return openpyxl.load_workbook(io.BytesIO(raw), data_only=True)


SSB_TIDS = sorted(p.name for p in TASKS.iterdir() if p.is_dir() and p.name.startswith("office-ssb-"))
SSB_EXPECT = {
    "office-ssb-47766": ("Total (2)", "'Total (2)'!K40:O42,'Total (2)'!K45:O47,'Total (2)'!K50:O52", 45),
    "office-ssb-50971": ("Sheet1", "'Sheet1'!G3:K14", 60),
    "office-ssb-50916": ("21-22 Schedule", "'21-22 Schedule'!C12:H301", 1740),
}
_SSB_CACHE = {}


def ssb_books(tid):
    if tid not in _SSB_CACHE:
        wi_raw = (TASKS / tid / "workspace" / "input.xlsx").read_bytes()
        wg_raw = bucket_read(tid, "golden.xlsx")
        _SSB_CACHE[tid] = (load_wb(wi_raw), load_wb(wg_raw), wg_raw, wi_raw)
    return _SSB_CACHE[tid]


def _grade(tid, rdir):
    return grade.grade(str(TASKS / tid), str(rdir))


def _run_dir(tmp_path, tid, name="run"):
    d = tmp_path / name
    if d.exists():
        shutil.rmtree(d)
    shutil.copytree(TASKS / tid / "workspace", d)
    return d


def _save(wb, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))


def _range_cells(wb, sh, rng):
    """单格区域（如 I6）在 openpyxl 里返回 Cell，多格区域返回 tuple[tuple[Cell]]。"""
    obj = wb[sh][rng]
    if hasattr(obj, "coordinate"):
        return [obj]
    return [c for row in obj for c in row]


# ------------------------------------------------------------------ C-F01 / C-F06：SSB 元数据与覆盖

RANGE_RE = re.compile(r"^'[^']+'![A-Z]{1,3}[0-9]+(?::[A-Z]{1,3}[0-9]+)?$")


def _parse_ranges(pos):
    parts = [p.strip() for p in re.split(r",(?=(?:[^']*'[^']*')*[^']*$)", pos) if p.strip()]
    for part in parts:
        assert RANGE_RE.match(part), f"answer_position 区域不规范：{part!r}"
    return parts


def test_cf06_ssb_metadata_well_formed():
    rows = {json.loads(l)["task_id"]: json.loads(l) for l in (ROOT / "manifest" / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()}
    assert len(SSB_TIDS) == 20
    for tid in SSB_TIDS:
        t = task_json(tid)
        assert isinstance(t.get("answer_sheet"), str) and t["answer_sheet"], f"{tid} answer_sheet 不应为空"
        parts = _parse_ranges(t["answer_position"])
        sheets = {p.rsplit("!", 1)[0].strip("'") for p in parts}
        assert sheets == {t["answer_sheet"]}, (tid, sheets, t["answer_sheet"])
        wg = ssb_books(tid)[1]
        assert t["answer_sheet"] in wg.sheetnames, (tid, t["answer_sheet"], wg.sheetnames)
        assert t["answer_position"] in t["prompt"], f"{tid} 题面未同步判分区域"
        assert ("工作表「" + t["answer_sheet"] + "」") in t["prompt"]
        r = rows[tid]
        assert r["answer_sheet"] == t["answer_sheet"] and r["answer_position"] == t["answer_position"], f"{tid} manifest.jsonl 未同步"


def test_cf01_three_tasks_grading_regions():
    for tid, (sheet, pos, n) in SSB_EXPECT.items():
        t = task_json(tid)
        assert t["answer_sheet"] == sheet and t["answer_position"] == pos, tid
        wg = ssb_books(tid)[1]
        cells = [c.coordinate for sh, rng in grade._ranges(t["answer_position"], t["answer_sheet"]) for c in _range_cells(wg, sh, rng)]
        assert len(cells) == n, (tid, len(cells))
    # 47766：恰好是 45 个数值格（不含 J 列标签与年份表头行）
    wg = ssb_books("office-ssb-47766")[1]["Total (2)"]
    got = {f"{col}{r}" for r in (40, 41, 42, 45, 46, 47, 50, 51, 52) for col in "KLMNO"}
    graded = {c.coordinate for sh, rng in grade._ranges(task_json("office-ssb-47766")["answer_position"], "Total (2)") for row in wg[rng] for c in row}
    assert graded == got
    # 50971：覆盖 H11（旧区域 G3:G13 漏掉的唯一新增值）与 G3:K14
    wg = ssb_books("office-ssb-50971")[1]["Sheet1"]
    assert wg["H11"].value == "AL2247"
    graded = {c.coordinate for sh, rng in grade._ranges(task_json("office-ssb-50971")["answer_position"], "Sheet1") for row in wg[rng] for c in row}
    assert {"G3", "K13", "H11", "K14"} <= graded and len(graded) == 60  # 5 列 × 12 行


def test_cf01_50916_golden_has_all_1128_course_cells():
    wg = ssb_books("office-ssb-50916")[1]["21-22 Schedule"]
    lookup = {wg.cell(r, 2).value: [wg.cell(r, c).value for c in range(3, 9)] for r in range(2, 9)}
    assert sorted(lookup) == list(range(1, 8))
    n_rows = n_cells = 0
    for r in range(12, 302):
        b = wg.cell(r, 2).value
        vals = [wg.cell(r, c).value for c in range(3, 9)]
        if isinstance(b, (int, float)):
            n_rows += 1
            assert vals == lookup[b], (r, b, vals)
            n_cells += sum(1 for v in vals if v is not None)
        else:
            assert all(v is None for v in vals), f"非上课日 {r} 行不应有课程：{vals}"
    assert n_rows == 188 and n_cells == 1128, (n_rows, n_cells)
    # 参考解在第一学期保留 INDEX/MATCH 公式
    wf = openpyxl.load_workbook(io.BytesIO(bucket_read("office-ssb-50916", "golden.xlsx")))["21-22 Schedule"]
    assert str(wf["C12"].value).startswith("=INDEX(") and str(wf["H12"].value).startswith("=INDEX(")


def test_ssb_golden_passes_and_input_fails(tmp_path):
    for tid in SSB_TIDS:
        t = task_json(tid)
        ext = t.get("ext", "xlsx")
        # golden 当答案 → pass
        d = _run_dir(tmp_path, tid, "golden_" + tid)
        (d / f"output.{ext}").write_bytes(bucket_read(tid, f"golden.{ext}"))
        r = _grade(tid, d)
        assert r["pass"] is True, (tid, "golden 应通过", r["detail"])
        # 原样交回 input → fail
        d2 = _run_dir(tmp_path, tid, "input_" + tid)
        shutil.copyfile(TASKS / tid / "workspace" / f"input.{ext}", d2 / f"output.{ext}")
        r2 = _grade(tid, d2)
        assert r2["pass"] is False, (tid, "原样 input 不应通过")
        shutil.rmtree(d); shutil.rmtree(d2)


def test_cf01_incomplete_answers_fail_and_complete_answers_pass(tmp_path):
    # 47766：只填旧的唯一判分格 K40 → fail；填满 45 个数值格 → pass
    tid = "office-ssb-47766"
    wi, wg = ssb_books(tid)[0], ssb_books(tid)[1]
    d = _run_dir(tmp_path, tid)
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    wb["Total (2)"]["K40"] = wg["Total (2)"]["K40"].value
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is False, "47766 只填 K40 不应通过"
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for sh, rng in grade._ranges(task_json(tid)["answer_position"], "Total (2)"):
        for row in wb[sh][rng]:
            for c in row:
                c.value = wg[sh][c.coordinate].value
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is True, "47766 填满 45 格应通过"
    shutil.rmtree(d)
    # 50971：只填旧区域 G3:G13（H11 留空）→ fail；填满 G3:K14 → pass
    tid = "office-ssb-50971"
    wg = ssb_books(tid)[1]
    d = _run_dir(tmp_path, tid)
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for r in range(3, 14):
        for col in "G":
            wb["Sheet1"][f"{col}{r}"] = wg["Sheet1"][f"{col}{r}"].value
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is False, "50971 只填旧区域 G3:G13 不应通过"
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for sh, rng in grade._ranges(task_json(tid)["answer_position"], "Sheet1"):
        for row in wb[sh][rng]:
            for c in row:
                c.value = wg[sh][c.coordinate].value
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is True, "50971 填满 G3:K14 应通过"
    shutil.rmtree(d)
    # 50916：只填旧的 C12:H14 → fail；填满 188 个上课日 × 6 列 → pass
    tid = "office-ssb-50916"
    wg = ssb_books(tid)[1]["21-22 Schedule"]
    lookup = {wg.cell(r, 2).value: [wg.cell(r, c).value for c in range(3, 9)] for r in range(2, 9)}
    d = _run_dir(tmp_path, tid)
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for r in range(12, 15):
        for c in range(3, 9):
            wb["21-22 Schedule"].cell(r, c).value = wg.cell(r, c).value
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is False, "50916 只填旧区域 C12:H14 不应通过"
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for r in range(12, 302):
        b = wb["21-22 Schedule"].cell(r, 2).value
        if isinstance(b, (int, float)):
            for c in range(3, 9):
                wb["21-22 Schedule"].cell(r, c).value = lookup[b][c - 3]
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is True, "50916 填满全部上课日六列应通过"
    shutil.rmtree(d)


# 其余题的 ungraded diff 逐类登记（不是题面要求）：浮点缓存精度 / 参考解辅助列 / 未要求单元格
def test_ssb_remaining_tasks_no_unexplained_ungraded_change():
    for tid in SSB_TIDS:
        t = task_json(tid)
        if tid in SSB_EXPECT:
            continue
        wi, wg = ssb_books(tid)[0], ssb_books(tid)[1]
        graded = {(sh, c.coordinate) for sh, rng in grade._ranges(t["answer_position"], t["answer_sheet"]) for c in _range_cells(wg, sh, rng)}
        outside = []
        for sh in wg.sheetnames:
            a, b = wg[sh], wi[sh] if sh in wi.sheetnames else None
            maxr = max(a.max_row, b.max_row if b else 0); maxc = max(a.max_column, b.max_column if b else 0)
            for r in range(1, maxr + 1):
                for c in range(1, maxc + 1):
                    gv = a.cell(r, c).value; iv = b.cell(r, c).value if b else None
                    if (gv is None and iv is None) or gv == iv:
                        continue
                    if isinstance(gv, float) and isinstance(iv, float) and abs(gv - iv) <= max(1e-9, abs(gv) * 1e-9):
                        continue  # 浮点缓存精度噪声
                    if (sh, a.cell(r, c).coordinate) in graded:
                        continue
                    outside.append((sh, a.cell(r, c).coordinate, gv, iv))
        if tid == "office-ssb-33722":
            assert all(sh == "Sheet1" and coord[0] == "C" for sh, coord, _, _ in outside), tid
            assert len(outside) <= 12
        elif tid == "office-ssb-37462":
            assert {x[1] for x in outside} <= {"F2", "I4", "I5", "I6", "J4", "J5", "J6"}, tid
        elif tid == "office-ssb-382-29":
            assert all(sh != "Totals" for sh, _, _, _ in outside), tid  # Employee 表的公式缓存丢失，不属题面要求
        elif tid == "office-ssb-57113":
            assert {x[1] for x in outside} <= {"A1"}, tid
        elif tid == "office-ssb-59902":
            assert {x[1] for x in outside} <= {"I6"}, tid
        else:
            assert outside == [], (tid, outside[:6])


# ------------------------------------------------------------------ C-F06：题面与金标一致（大小写/空白/表述）

def test_cf06_prompt_golden_consistency():
    t = task_json("office-ssb-50486")
    assert "display the text 'CHEP' or 'LOSCAM'" in t["prompt"] and "'Chep'" not in t["prompt"] and "'Loscam'" not in t["prompt"]
    wg = ssb_books("office-ssb-50486")[1]["Sheet1"]
    assert [wg[f"A{r}"].value for r in range(2, 6)] == ["CHEP", "CHEP", "LOSCAM", "LOSCAM"]
    t = task_json("office-ssb-53383")
    assert "indicating 'Matched'" in t["prompt"] and "'Not Matched'" in t["prompt"] and "'matched'" not in t["prompt"]
    wg = ssb_books("office-ssb-53383")[1]["worksheet2"]
    assert [wg[f"C{r}"].value for r in range(3, 7)] == ["Matched", "Not Matched", "Matched", "Matched"]
    t = task_json("office-ssb-438-18")
    assert "'OUPUT'" in t["prompt"] and "note the spelling" in t["prompt"]
    # 414-20：判分区含空白格，题面不再要求把答案区每格都写值，而是说明应留空保持空白
    t = task_json("office-ssb-414-20")
    assert "应留空的单元格请保持空白" in t["prompt"]
    wg = ssb_books("office-ssb-414-20")[1]["Sheet1"]
    assert wg["A1"].value == "Invoice No." and all(wg[f"A{r}"].value is None for r in range(2, 19))
    # 374-31：明确“A 列为空即整行删除”，且 VBA 题注明只需提交工作簿
    t = task_json("office-ssb-374-31")
    assert "只看该行的 A 列是否为空" in t["prompt"] and "无需提交 VBA/宏代码" in t["prompt"]
    for tid in ("office-ssb-105-24", "office-ssb-374-31", "office-ssb-414-20", "office-ssb-382-29"):
        assert "无需提交" in task_json(tid)["prompt"] and "VBA" in task_json(tid)["prompt"], tid
    # 50916 题面点明整张日历范围与“非上课日空白”
    t = task_json("office-ssb-50916")
    assert "C12:H301" in t["prompt"] and "非上课日" in t["prompt"]
    # 47766 / 50971 题面同步新判分区域（已由 metadata 测试覆盖，此处补关键子串）
    assert "K40:O42" in task_json("office-ssb-47766")["prompt"] and "G3:K14" in task_json("office-ssb-50971")["prompt"]


def test_cf06_414_20_row_delete_semantics(tmp_path):
    tid = "office-ssb-414-20"
    d = _run_dir(tmp_path, tid)
    wb = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    ws = wb["Sheet1"]
    first = next(r for r in range(1, ws.max_row + 1) if str(ws.cell(r, 1).value or "").strip().lower() == "invoice no.")
    ws.delete_rows(1, first - 1)
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is True, "414-20 删除 Invoice No. 以上行应通过"
    # 正确删行后又在 A2 乱写 → 失败（旧模板“把 A1:A18 都写值”会失分）
    wb["Sheet1"]["A2"] = "extra"
    _save(wb, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is False
    shutil.rmtree(d)


# ------------------------------------------------------------------ C-F02：long-lb2-6719

def test_cf02_lb2_6719_answer_matches_player_data():
    tid = "long-lb2-6719bce5bb02136c067d4447"
    t = task_json(tid)
    assert "Which of the following players receives the most golds in total in the game?" in t["prompt"]
    assert "Which player wins the most golds in the game?" not in t["prompt"]
    ans = json.loads(bucket_read(tid, "answer.json").decode("utf-8"))["answer"]
    opts = dict(re.findall(r"^([A-D])\. (player_[0-9]+)$", t["prompt"], flags=re.M))
    assert opts == {"A": "player_3", "B": "player_4", "C": "player_7", "D": "player_9"}
    ctx = json.loads((TASKS / tid / "workspace" / "context.txt").read_text(encoding="utf-8"))
    players = ctx["player_data"]
    assert [p["id"] for p in players] == [f"player_{i}" for i in range(10)]
    # responses 每轮是 records 的一个排列，不是按玩家顺序；金标必须按 player_data 对齐
    for ri, rr in enumerate(ctx["round_records"]):
        assert sorted(rr["responses"]) == sorted(p["records"][ri] for p in players)
    totals = {p["id"]: sum(p["utility"]) for p in players}
    assert totals["player_2"] == 158 and max(totals, key=totals.get) == "player_2"  # 全体最高不在选项里
    assert totals["player_4"] == 156 and totals["player_7"] == 153
    best = max(opts, key=lambda k: totals[opts[k]])
    assert opts[best] == "player_4" and best == "B"
    assert ans == best, (ans, best, totals)
    # 旧的错位下标口径（把 responses[i] 当 player_i）才会得到 player_7；确保题面/金标不再依赖它
    assert ans != "C"


# ------------------------------------------------------------------ C-F03：xlsx 元数据脱敏

PATH_TRACE = re.compile(r"[A-Za-z]:\\|/Users/|/home/|d\.docs\.live\.net|test_data_leakage|Temporary%20Directory|Temporary Directory|DOCUME~|LOCALS~|Desktop|AppData|OneDrive")


def _xlsx_names_bytes():
    out = []
    z = bucket()
    for info in z.infolist():
        if info.filename.lower().endswith((".xlsx", ".xlsm")):
            out.append(("答案桶:" + info.filename, z.read(info)))
    for tid in sorted(p.name for p in TASKS.iterdir() if p.is_dir()):
        wdir = TASKS / tid / "workspace"
        if not wdir.is_dir():
            continue
        for p in sorted(wdir.rglob("*")):
            if p.is_file() and p.suffix.lower() in (".xlsx", ".xlsm"):
                out.append((f"tasks/{tid}/workspace/{p.relative_to(wdir).as_posix()}", p.read_bytes()))
    return out


def _tag_vals(txt, tag):
    return [m.group(1).strip() for m in re.finditer(r"<" + tag + r"(?:\s[^>]*)?>([^<]*)</" + tag + r">", txt)]


def test_cf03_all_xlsx_metadata_sanitized():
    items = _xlsx_names_bytes()
    assert len(items) == 40, len(items)  # 20 个 workspace input + 20 个答案桶 golden
    for label, raw in items:
        z = zipfile.ZipFile(io.BytesIO(raw))
        assert z.testzip() is None, label
        names = set(z.namelist())
        if "docProps/core.xml" in names:
            txt = z.read("docProps/core.xml").decode("utf-8")
            for v in _tag_vals(txt, "dc:creator") + _tag_vals(txt, "cp:lastModifiedBy"):
                assert v == "Anonymous", (label, v)
            assert not PATH_TRACE.search(txt), label
        if "docProps/app.xml" in names:
            txt = z.read("docProps/app.xml").decode("utf-8")
            for v in _tag_vals(txt, "Company") + _tag_vals(txt, "Manager"):
                assert v in ("", "Anonymous"), (label, v)
            assert not PATH_TRACE.search(txt), label
        if "docProps/custom.xml" in names:
            assert not PATH_TRACE.search(z.read("docProps/custom.xml").decode("utf-8")), label
        wb = z.read("xl/workbook.xml").decode("utf-8")
        assert "absPath" not in wb, label
        assert not PATH_TRACE.search(wb), label
        for n in names:
            if n.startswith("xl/externalLinks/_rels/") and n.endswith(".rels"):
                txt = z.read(n).decode("utf-8")
                for target in re.findall(r'Target="([^"]*)"', txt):
                    assert not any(ch in target for ch in "/\\:") and not target.lower().startswith("http"), (label, n, target)
                    assert target == "external_link.xls", (label, target)
    # 37462 的 input 与 golden 外链目标都应中性化，且表格数据/公式仍能加载
    for label, raw in items:
        if "office-ssb-37462" in label:
            z = zipfile.ZipFile(io.BytesIO(raw))
            assert b"external_link.xls" in z.read("xl/externalLinks/_rels/externalLink1.xml.rels")
            assert b"d.docs.live.net" not in b"".join(z.read(n) for n in z.namelist())
            wb37462 = load_wb(raw)
            assert "DATABASE Countries" in wb37462.sheetnames and wb37462["DATABASE Countries"]["A4"].value == "India"
            if "答案桶" in label:
                assert wb37462["DATABASE Countries"]["F4"].value == 0


def test_cf03_strip_xlsx_meta_cleans_dirty_probe_and_keeps_values(tmp_path):
    raw = bucket_read("office-ssb-37462", "golden.xlsx")
    zin = zipfile.ZipFile(io.BytesIO(raw))
    dirty = tmp_path / "dirty.xlsx"
    with zipfile.ZipFile(dirty, "w", zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info)
            if info.filename == "docProps/core.xml":
                data = data.replace(b"<dc:creator>Anonymous</dc:creator>", b"<dc:creator>Dirty Author</dc:creator>")
                data = data.replace(b"<cp:lastModifiedBy>Anonymous</cp:lastModifiedBy>", b"<cp:lastModifiedBy>Other Person</cp:lastModifiedBy>")
            elif info.filename == "xl/externalLinks/_rels/externalLink1.xml.rels":
                data = data.replace(b'Target="external_link.xls"', b'Target="C:\\Users\\someone\\secret.xls"')
            elif info.filename == "xl/workbook.xml":
                data = data.replace(b"<calcPr", b'<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="x15"><x15ac:absPath url="/Users/someone/secret/" xmlns:x15ac="http://schemas.microsoft.com/office/spreadsheetml/2010/11/ac"/></mc:Choice></mc:AlternateContent><calcPr')
            zout.writestr(info, data)
    before = load_wb(dirty.read_bytes())["DATABASE Countries"]
    vals_before = {(c.coordinate, c.value) for row in before.iter_rows() for c in row if c.value is not None}
    assert strip_xlsx_meta.strip_one(str(dirty)) is True
    assert strip_xlsx_meta.strip_one(str(dirty)) is False  # 幂等
    z = zipfile.ZipFile(dirty)
    core = z.read("docProps/core.xml").decode("utf-8")
    assert "<dc:creator>Anonymous</dc:creator>" in core and "Dirty Author" not in core and "Other Person" not in core
    assert b"absPath" not in z.read("xl/workbook.xml")
    rels = z.read("xl/externalLinks/_rels/externalLink1.xml.rels").decode("utf-8")
    assert 'Target="external_link.xls"' in rels and "someone" not in rels
    after = load_wb(dirty.read_bytes())["DATABASE Countries"]
    vals_after = {(c.coordinate, c.value) for row in after.iter_rows() for c in row if c.value is not None}
    assert vals_before == vals_after


# ------------------------------------------------------------------ C-F04：105-24 PII 合成双射

NEW_ROSTER = [
    ("zz100001", "Avery Nolan"), ("zz100002", "Blair Sutton"), ("zz100003", "Casey Mercer"),
    ("zz100004", "Devon Hartley"), ("zz100005", "Emery Langford"), ("zz100006", "Finley Oakes"),
    ("zz100007", "Gray Linden"), ("zz100008", "Harper Quinn"), ("zz100009", "Indigo Vale"),
    ("zz100010", "Jordan Ashby"), ("zz100011", "Kendall Rowe"), ("zz100012", "Logan Petrie"),
    ("zz100013", "Marlow Chen"), ("zz100014", "Nolan Reyes"), ("zz100015", "Oakley Tran"),
    ("zz100016", "Parker Wynn"), ("zz100017", "Quinn Sato"),
]
# 旧真实姓名/工号只以 sha256 前 24 位形式留作“不得再出现”的黑名单（不把 PII 写回测试）
OLD_PII_HASHES = {
    "982c895a71f811203f2561e5", "d1b82011eac290359a01cca0", "4829c024388a7913271b88ad", "01563af3f832d9ffedc8e256",
    "6f451a02f60f9e3a2f77ea67", "202cce06b15391115b6a0df1", "d2d2db0cab18244b886ca535", "43a836a99826f1f685638399",
    "00c3fcc73621ef254a92971f", "8baaf23809a82a1859eec36f", "9ced9ee5700642615f595410", "60b8a67ee3e1f7a8fd261121",
    "8d2a989f0e44f30a7e141d4d", "3a398d9b9437aaca9f377134", "b336cba53e7089c93a695d89", "a67350e8ff329fa83196704b",
    "8ebf4d19521c3c22feffee07", "9d30ad7caf6f041717f214c1", "651cc9bfd0a8632366c1a4a6", "d06e049a26b826816648d8e8",
    "22fd8e1d86dfde40ef3b2340", "4bc589214453b5a91e9b6975", "e60288011e1915919abe6ebe", "f54e0fc58c46f478b83da8ab",
    "671b3d871290bc1645e4849e", "3b320328d358c427ccc44fea", "6df799bc28b5477d6878bdf7", "42ce4eaba2d0a8d21cf4fe94",
    "8313a35fd22f01a3c6c30dd8", "c4a42662bff77e2fb5180428", "716645236c84dfb164e70c94", "8b673273a5bd8be9d53556ae",
    "00e7b827de8e739163248c07", "b1e40e05e9a42da19541d71a", "43ffd3cc9f57c000d4eff5df",
}


def _h(tok):
    return hashlib.sha256(tok.encode("utf-8")).hexdigest()[:24]


def _assert_no_old_pii(label, raw_xml_bytes):
    txt = raw_xml_bytes.decode("utf-8", "replace")
    text = re.sub(r"<[^>]+>", " ", txt)
    tokens = re.findall(r"[A-Za-z0-9]+", text)
    for i in range(len(tokens)):
        for n in (1, 2, 3, 4):
            if i + n <= len(tokens):
                assert _h(" ".join(tokens[i:i + n])) not in OLD_PII_HASHES, (label, tokens[i:i + n])


def test_cf04_105_24_pii_replaced_bijectively(tmp_path):
    tid = "office-ssb-105-24"
    wi, wg, wg_raw, wi_raw = ssb_books(tid)
    ids = [a for a, b in NEW_ROSTER]; names = [b for a, b in NEW_ROSTER]
    for label, wb in (("input", wi), ("golden", wg)):
        prod = wb["Productivity"]
        got = [(prod.cell(r, 1).value, prod.cell(r, 2).value) for r in range(4, 21)]
        assert got == NEW_ROSTER, (label, got[:3])
    mapping = dict(NEW_ROSTER)
    for col in ("C", "K"):
        for r in range(2, 24):
            iv = wi["Open"][f"{col}{r}"].value; gv = wg["Open"][f"{col}{r}"].value
            if r == 2:  # 表头 "Last Extract:" / "Author"
                assert iv == gv
                continue
            if r == 3:  # 表头 "Author" / "DescEmployeeResp.for job"
                assert iv == gv
                continue
            assert iv in mapping, (label, col, r, iv)
            assert gv == mapping[iv], (col, r, iv, gv)
    # 旧 PII 不得残留在任何 XML 成员（含注释作者/docProps）或题面里
    for label, raw in (("input", wi_raw), ("golden", wg_raw)):
        z = zipfile.ZipFile(io.BytesIO(raw))
        for n in z.namelist():
            if n.endswith((".xml", ".rels")):
                _assert_no_old_pii(f"{label}:{n}", z.read(n))
    _assert_no_old_pii("task.json", (TASKS / tid / "task.json").read_bytes())
    # 判分：golden 作答案 pass（已由总测试覆盖）；正确替换两份 C/K 的答卷 pass；只换 C 列 fail
    wi_new = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for col in ("C", "K"):
        for r in range(2, 24):
            wi_new["Open"][f"{col}{r}"] = wg["Open"][f"{col}{r}"].value
    d = _run_dir(tmp_path, tid)
    _save(wi_new, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is True, "105-24 正确把 C、K 两列 ID 换成姓名应通过"
    wi_part = openpyxl.load_workbook(str(TASKS / tid / "workspace" / "input.xlsx"))
    for r in range(2, 24):
        wi_part["Open"][f"C{r}"] = wg["Open"][f"C{r}"].value
    _save(wi_part, d / "output.xlsx")
    assert _grade(tid, d)["pass"] is False, "105-24 只换 C 列、K 列仍是工号不应通过"
    shutil.rmtree(d)


# ------------------------------------------------------------------ C-F05：long-needle-single 去固定偏移/标记

NEEDLE_SPEC = [("S", 40), ("M", 100), ("L", 200)]


def _needle_scan(tid):
    ws = TASKS / tid / "workspace"
    vals = {}; raw_hits = 0; production = 0
    for p in sorted((ws / "src").rglob("*.py")):  # 只看 src/（tests/ 的副本单独读）
        rel = p.relative_to(ws).as_posix()
        text = p.read_text(encoding="utf-8")
        if "production" in text:
            production += 1
        for ln in text.splitlines():
            s = ln.strip()
            m = re.match(r"^(#\s*)?(ORDER_SERVICE_TIMEOUT_MS\w*|ORDERS_SERVICE_TIMEOUT_MS|ORDER_SERVICE_TIMEOUT_S)\s*=\s*([0-9]+)", s)
            if m:
                vals.setdefault((m.group(1) or "") + m.group(2), []).append(int(m.group(3)))
    return vals, production


def test_cf05_needle_single_no_fixed_offsets_or_markers():
    rows = {json.loads(l)["task_id"]: json.loads(l) for l in (ROOT / "manifest" / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()}
    offsets = {k: [] for k in ("OLD", "ORDERS", "DEFAULT", "S", "tests", "COMMENTED")}
    for size, n in NEEDLE_SPEC:
        for rep in (0, 1):
            tid = f"long-needle-single-{size}-{rep}"
            t = task_json(tid)
            ans = json.loads(bucket_read(tid, "answer.json").decode())["answer"]
            # 判别器同款：src/ 下未被注释、精确同名赋值恰好一个且等于答案
            ws = TASKS / tid / "workspace"
            truth = []
            for p in sorted((ws / "src").rglob("*.py")):
                for ln in p.read_text(encoding="utf-8").splitlines():
                    m = re.fullmatch(r"ORDER_SERVICE_TIMEOUT_MS\s*=\s*([0-9]+)", ln.strip())
                    if m:
                        truth.append((p.relative_to(ws).as_posix(), int(m.group(1)), "#" in ln))
            assert len(truth) == 1 and truth[0][1] == ans and truth[0][2] is False, (tid, truth, ans)
            # 没有任何文件再带 # production 标记
            for p in ws.rglob("*"):
                if p.is_file() and p.suffix in (".py", ".md", ".txt", ".json"):
                    assert "# production" not in p.read_text(encoding="utf-8"), (tid, p)
            # 至少多候选：同名注释旧值 + 近似名干扰 + tests 副本
            vals, production = _needle_scan(tid)
            assert production == 0, tid
            assert vals["ORDER_SERVICE_TIMEOUT_MS"] == [ans], (tid, vals)
            assert vals.get("# ORDER_SERVICE_TIMEOUT_MS"), (tid, vals)
            assert vals.get("ORDER_SERVICE_TIMEOUT_MS_OLD") and vals["ORDER_SERVICE_TIMEOUT_MS_OLD"][0] != ans
            assert vals.get("ORDERS_SERVICE_TIMEOUT_MS") and vals["ORDERS_SERVICE_TIMEOUT_MS"][0] != ans
            assert vals.get("ORDER_SERVICE_TIMEOUT_MS_DEFAULT") and vals["ORDER_SERVICE_TIMEOUT_MS_DEFAULT"][0] != ans
            assert vals.get("ORDER_SERVICE_TIMEOUT_S") and vals["ORDER_SERVICE_TIMEOUT_S"][0] != ans
            tests_txt = (ws / "tests" / "test_timeouts.py").read_text(encoding="utf-8")
            tests_val = int(re.search(r"ORDER_SERVICE_TIMEOUT_MS\s*=\s*([0-9]+)", tests_txt).group(1))
            assert tests_val != ans
            offsets["OLD"].append(ans - vals["ORDER_SERVICE_TIMEOUT_MS_OLD"][0])
            offsets["ORDERS"].append(ans - vals["ORDERS_SERVICE_TIMEOUT_MS"][0])
            offsets["DEFAULT"].append(ans - vals["ORDER_SERVICE_TIMEOUT_MS_DEFAULT"][0])
            offsets["S"].append(ans - vals["ORDER_SERVICE_TIMEOUT_S"][0])
            offsets["tests"].append(tests_val - ans)
            offsets["COMMENTED"].append(ans - vals["# ORDER_SERVICE_TIMEOUT_MS"][0])
            # 生成器可复现：同一种子重跑 n_single 得到同一答案与同一 workspace
            rng = random.Random(f"{gen_selfmade.SEED}-needle-single-{size}-{rep}")
            files, q, a = gen_selfmade.n_single(rng, n)
            assert a == ans and q == t["prompt"].split("\n把最终答案")[0]
            for rel, lines_ in files.items():
                assert (ws / rel).read_text(encoding="utf-8") == "\n".join(lines_) + "\n", (tid, rel)
            chars = sum(len("\n".join(v) + "\n") for v in files.values())
            assert t["repo_chars"] == chars and rows[tid]["repo_chars"] == chars, (tid, t["repo_chars"], chars)
    # 旧版固定偏移（OLD=val-250、ORDERS=val+17、tests=val+1000、S=val//1000+1）必须全部消失
    assert all(abs(x) != 250 for x in offsets["OLD"]) and len(set(offsets["OLD"])) >= 5, offsets["OLD"]
    assert all(x != -17 for x in offsets["ORDERS"]) and len(set(offsets["ORDERS"])) >= 5, offsets["ORDERS"]
    assert all(x != 1000 for x in offsets["tests"]) and len(set(offsets["tests"])) >= 5, offsets["tests"]
    assert len(set(offsets["DEFAULT"])) >= 5 and len(set(offsets["COMMENTED"])) >= 5, offsets
    # S 干扰项也不得是 val//1000+1 的固定规则
    for size, n in NEEDLE_SPEC:
        for rep in (0, 1):
            tid = f"long-needle-single-{size}-{rep}"
            ans = json.loads(bucket_read(tid, "answer.json").decode())["answer"]
            vals, _ = _needle_scan(tid)
            assert vals["ORDER_SERVICE_TIMEOUT_S"][0] != ans // 1000 + 1, tid


# ------------------------------------------------------------------ C-F07：office-self-organize 合法二进制

def test_cf07_organize_files_are_valid_entities(tmp_path):
    # 结构断言（魔数/zip/PDF 头尾/大小）始终执行；三方解析器是可选增强，CI 没装也不应红。
    try:
        import docx as _docx
    except Exception:
        _docx = None
    try:
        from PIL import Image
    except Exception:
        Image = None
    try:
        import fitz
    except Exception:
        fitz = None
    for tid in ("office-self-organize-0", "office-self-organize-1"):
        expected = json.loads(bucket_read(tid, "expected.json").decode("utf-8"))
        inbox = TASKS / tid / "workspace" / "inbox"
        files = expected["files"]
        assert len(files) == 33 and expected["root"] == "inbox"
        kinds = {"jpg": 0, "pdf": 0, "docx": 0}
        for dest in files:
            src = inbox / os.path.basename(dest)
            assert src.is_file(), (tid, dest)
            raw = src.read_bytes()
            assert grade.read(str(src)) == files[dest], (tid, dest)  # 判分器解码口径一致
            ext = src.suffix.lower()
            if ext == ".jpg":
                kinds["jpg"] += 1
                assert raw[:2] == b"\xff\xd8" and raw[-2:] == b"\xff\xd9" and len(raw) >= 400, (tid, dest, len(raw))
                assert b"scan id=" in raw  # COM 段里带该文件自己的 id
                if Image is not None:
                    im = Image.open(io.BytesIO(raw)); im.load(); assert im.format == "JPEG" and im.size == (16, 16)
            elif ext == ".pdf":
                kinds["pdf"] += 1
                assert raw.startswith(b"%PDF-1.") and b"%%EOF" in raw and len(raw) >= 400, (tid, dest, len(raw))
                if fitz is not None:
                    doc = fitz.open(stream=raw, filetype="pdf")
                    assert doc.page_count == 1 and "Scan id=" in doc[0].get_text()
            elif ext == ".docx":
                kinds["docx"] += 1
                assert raw[:2] == b"PK" and len(raw) >= 500, (tid, dest, len(raw))
                z = zipfile.ZipFile(io.BytesIO(raw)); assert z.testzip() is None
                assert {"[Content_Types].xml", "_rels/.rels", "word/document.xml"} <= set(z.namelist())
                docxml = z.read("word/document.xml")
                assert b"<w:document" in docxml and (b"Report id=" in docxml or b"Blank template" in docxml)
                if _docx is not None:
                    d = _docx.Document(io.BytesIO(raw)); assert len(d.paragraphs) >= 1
            elif ext in (".txt", ".md"):
                assert raw.decode("utf-8").strip()
            else:
                raise AssertionError(f"未知扩展名 {dest}")
        assert min(kinds.values()) >= 5 and sum(kinds.values()) >= 20, (tid, kinds)  # 两种题型各自随机抽到三类二进制文件
        # 正确解：按 expected 目标路径原字节移动 → pass
        run = _run_dir(tmp_path, tid, "organize_" + tid)
        for dest in files:
            src = run / "inbox" / os.path.basename(dest)
            dst = run / "inbox" / dest
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
        r = _grade(tid, run)
        assert r["pass"] is True, (tid, r["detail"])
        # 错答 1：把一个 docx 内容改坏 → fail
        victim = next(k for k in files if k.endswith(".docx"))
        (run / "inbox" / victim).write_bytes(b"changed")
        assert _grade(tid, run)["pass"] is False
        shutil.rmtree(run)
        # 错答 2：空答（原样交回 workspace，未移动任何文件）→ fail
        run2 = _run_dir(tmp_path, tid, "organize_empty_" + tid)
        assert _grade(tid, run2)["pass"] is False
        shutil.rmtree(run2)


# ------------------------------------------------------------------ 答案桶 / manifest 一致性

def test_bucket_and_manifest_consistency():
    z = bucket()
    names = z.namelist()
    covered = {n.split("/", 1)[0] for n in names}
    tids = [p.name for p in TASKS.iterdir() if p.is_dir() and not p.name.startswith("_")]
    assert len(tids) == 170 and covered == set(tids), (len(tids), len(covered))
    for tid in tids:
        assert not (TASKS / tid / "hidden").exists(), f"{tid} 明文 hidden/ 应已收回答案桶"
    # check_tasks 的 xlsx 脱敏门禁在真实题库上应为 0 问题
    probs = []
    n = check_tasks.check_xlsx_hygiene(str(TASKS), sorted(tids), probs)
    assert n >= 40 and probs == [], probs[:5]
    rows = {json.loads(l)["task_id"]: json.loads(l) for l in (ROOT / "manifest" / "manifest.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()}
    assert set(rows) == set(tids)
    for tid in tids:
        t = task_json(tid)
        r = rows[tid]
        for k in ("role", "grader", "license", "source", "dimension"):
            if k in r:
                assert r[k] == t.get(k), (tid, k)
        for k in ("answer_sheet", "answer_position", "repo_chars"):
            if k in r or k in t:
                assert r.get(k) == t.get(k), (tid, k)
    # workspace_files.json 与实际文件哈希一致（抽查本次改动过的、以及全部题的文件集合）
    wf = json.loads((ROOT / "manifest" / "workspace_files.json").read_text(encoding="utf-8"))
    for tid in ("office-ssb-105-24", "office-ssb-37462", "office-self-organize-0", "office-self-organize-1", "long-needle-single-M-1"):
        wdir = TASKS / tid / "workspace"
        actual = {p.relative_to(wdir).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()[:16] for p in wdir.rglob("*") if p.is_file()}
        assert wf[tid] == actual, tid

