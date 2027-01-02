"""Offline grading and transfer contracts, using synthetic answers only."""
import json
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import answers, bench, check_tasks, exchange, external_suite, grade, grade_runs, outcomes  # noqa: E402


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")


@pytest.mark.parametrize("text, expected", [
    ("342", 342), ("+342.00", 342), ("答案是 −342。", -342), ("－342", -342),
    ("- 342", -342), ("−\n342", -342), ("− 1,234,567.00", -1234567), ("1,234", 1234),
    ("9007199254740993.0", 9007199254740993),
    ("src/account_user_33.py: 1789", 1789), ("方案 2，答案：342。（过程 500+734）", 342),
    ("12 或 13", None), ("12 或 13\n342", 342), ("3,42", None), ("34,,2", None),
    ("12,345,67", None), ("342.00000000000001", None), ("342.5", None),
    ("3.42e2", None), ("1e-342", None), ("--342", None), (".342", None),
    ("答案：3,42（过程里出现 342）", None), ("--- 342", None), ("答案：342/2", None),
])
def test_exact_integer_tokens(text, expected):
    assert grade.pick_int(text) == expected


def test_negative_integer_grading_and_identity(tmp_path):
    task, work = tmp_path / "synthetic", tmp_path / "work"
    work.mkdir()
    _write(task / "task.json", dict(task_id=task.name, grader="exact_int", prompt="integer"))
    _write(task / "hidden/answer.json", {"answer": -342})
    (work / "ANSWER.txt").write_text("答案：−342", encoding="utf-8")
    result = grade.grade(str(task), str(work))
    assert result["pass"]
    assert result["grading_id"] and result["grading_id"] == grade_runs._expected_grading_id(str(task))


def _office(tmp_path, prompt=None, name="prompt.md"):
    task = tmp_path / "suite" / "office"
    (task / "inputs").mkdir(parents=True)
    _write(task / "task_manifest.json", dict(task_id="O17", outputs={"out.csv": {"key": "id"}}))
    if prompt is not None:
        (task / name).write_text(prompt, encoding="utf-8")
    return task


@pytest.mark.parametrize("plan", [True, False])
@pytest.mark.parametrize("prompt", [None, "  \n\t", "\ufeff\u3000\n"])
def test_office_prompt_required_before_launch(tmp_path, monkeypatch, prompt, plan):
    task = _office(tmp_path, prompt)
    cfg = dict(suite_dir=str(task.parent), arms={"std": {"proxy_port": 8701}}, final_stage="stage1",
               model="mock", seed=1,
               stages={"stage1": dict(rep_from=0, rep_to=1)})
    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench.run_bench, "prepare_experiment", lambda cfg: cfg)
    monkeypatch.setattr(bench, "run_slots", lambda *a, **kw: pytest.fail("unexpected launch"))
    with pytest.raises(ValueError, match="O17.*任务说明"):
        bench.cmd_stage(SimpleNamespace(plan=plan), "stage1")


@pytest.mark.parametrize("name", external_suite.PROMPT_CANDIDATES)
def test_office_prompt_aliases(tmp_path, name):
    task = _office(tmp_path, "\ufeff  输出 out.csv。\n", name)
    assert external_suite.load_task_dir(task)["prompt"] == "输出 out.csv。"


@pytest.mark.parametrize("headers", [[], ["id", "result"]])
@pytest.mark.parametrize("body, valid", [
    ('id,result\n1,"a,b"\n2,\n\n', True), ("result\nyes\n", False),
    ("id, id\n1,2\n", False), ("id,result\n1\n", False),
    ("id,result\n1,a,b\n", False), ("id,result\n1,a\n1,b\n", False),
    ("id,result\n ,a\n", False), ("id,result\n", False), ('id,result\n1,"oops', False),
    ("id,result\n1,a\n,,\n", False), ("id,result\n1,a\n,\n", False),
    ('id,result\n1,"first\nsecond"\n', True),
])
def test_structural_csv_contract(tmp_path, headers, body, valid):
    (tmp_path / "out.csv").write_text(body, encoding="utf-8")
    task = {"outputs": {"out.csv": {"key": "id", "headers": headers}}}
    score = grade.g_office_structural(task, "", str(tmp_path))
    assert score["pass"] is valid and bool(score["detail"]["issues"]) is not valid
    assert score["detail"]["mode"] == "structural_only" and not outcomes.usable(score)
    if not valid:
        assert score["frac"] < 1


def test_all_public_manifest_fields_match_generator(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    bench.cmd_manifest()

    def rows(root):
        return [json.loads(line) for line in (root / "manifest/manifest.jsonl").read_bytes().splitlines()]

    published = rows(ROOT)
    upstream = json.loads((ROOT / "manifest/upstream.json").read_bytes())
    local_only = {r["task_id"] for r in upstream["tasks"]} - {r["task_id"] for r in published}
    assert published == [r for r in rows(tmp_path) if r["task_id"] not in local_only]


def test_check_tasks_detects_public_field_drift(tmp_path, monkeypatch, capsys):
    task = tmp_path / "tasks/project"
    meta = dict(task_id=task.name, dimension="test", source="synthetic", source_id="sample", license="MIT",
                role="main", grader="repo_python", test_files=["test.py"], submission_files=["app.py"],
                prompt="synthetic", role_note="internal note", timeout_s=1)
    _write(task / "task.json", meta)
    _write(task / "hidden/example.json", {})
    answers.pack(str(task.parent))
    monkeypatch.setattr(bench, "TASKS", str(task.parent))
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["check_tasks.py", "--root", str(tmp_path)])
    bench.cmd_manifest()
    path = tmp_path / "manifest/manifest.jsonl"
    row = json.loads(path.read_bytes())
    assert row["batch"] == "base" and not {"prompt", "revision_prompt", "role_note"} & row.keys()
    assert check_tasks.main() == 0
    row.pop("batch")
    _write(path, row)
    assert check_tasks.main() == 0
    for field, value in (("submission_files", None), ("test_files", ["other.py"]), ("timeout_s", True),
                         ("batch", "agent_v7"), ("revision_prompt", "private text"),
                         ("unexpected", 1), ("role_note", meta["role_note"])):
        changed = dict(row)
        if value is None:
            del changed[field]
        else:
            changed[field] = value
        _write(path, changed)
        assert check_tasks.main() == 1
        result = capsys.readouterr().out
        assert "manifest.jsonl" in result and field in result and meta["role_note"] not in result


def _workbook(path, value, *, total=2):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws["A1"], ws["B1"], ws["B2"] = "total", total, value
    ws["D1"] = "=1+1"
    wb.create_sheet("Other")["B2"] = "=1+1"
    wb.save(path)
    wb.close()


@pytest.mark.parametrize("original", [None, 4])
def test_uncomputed_formula_is_a_mismatch_only_in_answer_cells(tmp_path, original):
    task, work = tmp_path / "sheet", tmp_path / "work"
    (task / "workspace").mkdir(parents=True)
    (task / "hidden").mkdir()
    work.mkdir()
    _write(task / "task.json", dict(task_id=task.name, grader="ssb_cells", prompt="spreadsheet",
                                   answer_sheet="Summary", answer_position="$B$1:B2,Summary!B2"))
    _workbook(task / "workspace/input.xlsx", original, total=0)
    _workbook(task / "hidden/golden.xlsx", None)
    for value in (None, "=1+1", 2):
        _workbook(work / "output.xlsx", value)
        result = grade.grade(str(task), str(work))
        detail = result["detail"]
        assert result["pass"] is (value is None)
        assert result["frac"] == (1.0 if value is None else 0.5)
        assert detail["cells"] == 2
        assert bool(detail.get("uncomputed_formula")) is (value == "=1+1")
        if value is not None:
            assert [m[:2] for m in detail["mismatches"]] == [("Summary", "B2")]
        if value == "=1+1":
            assert detail["uncomputed_cells"] == ["Summary!B2"]


@pytest.mark.parametrize("expected, formula, kind, cache, passed", [
    (0, "=2-2", "n", "0", True),
    (None, '=""', "str", "", True),
    (None, '="result"', "str", None, False),
    (None, "=2+2", "n", "", False),
])
def test_formula_cache_type_and_presence(tmp_path, expected, formula, kind, cache, passed):
    (tmp_path / "hidden").mkdir()
    _workbook(tmp_path / "hidden/golden.xlsx", expected)
    _workbook(tmp_path / "formula.xlsx", formula)
    # Both an Excel empty-string cache and an uncomputed formula read as None in data_only mode.
    with zipfile.ZipFile(tmp_path / "formula.xlsx") as src, zipfile.ZipFile(tmp_path / "output.xlsx", "w") as dst:
        for name in src.namelist():
            data = src.read(name)
            if name == "xl/worksheets/sheet1.xml":
                sheet = ET.fromstring(data)
                cell = sheet.find(".//{*}c[@r='B2']")
                cell.set("t", kind)
                value = cell.find("{*}v")
                if cache is None:
                    cell.remove(value)
                else:
                    value.text = cache
                data = ET.tostring(sheet)
            dst.writestr(name, data)
    task = dict(answer_position="Summary!B2")
    score = grade.g_ssb_cells(task, str(tmp_path), str(tmp_path))
    assert score["pass"] is passed
    assert bool(score["detail"].get("uncomputed_formula")) is not passed


def test_missing_formula_cache_is_reported_even_when_sheet_was_cleared(tmp_path):
    import openpyxl
    (tmp_path / "hidden").mkdir()
    _workbook(tmp_path / "hidden/golden.xlsx", 2)
    wb = openpyxl.Workbook()
    wb.active.title = "Summary"
    wb.active["B2"] = "=1+1"
    wb.save(tmp_path / "output.xlsx")
    wb.close()
    result = grade.g_ssb_cells(dict(answer_position="Summary!B2"), str(tmp_path), str(tmp_path))
    assert not result["pass"] and "清空" in result["detail"]["reason"]
    assert result["detail"]["uncomputed_cells"] == ["Summary!B2"]


@pytest.mark.parametrize("case_count, failure", [(27, "wall"), (12, "no_cpu"), (1, None)])
def test_js_reruns_keep_all_timings_and_first_final_timeout(tmp_path, monkeypatch, case_count, failure):
    task, work = tmp_path / "js", tmp_path / "work"
    (task / "hidden").mkdir(parents=True)
    work.mkdir()
    _write(task / "task.json", dict(task_id=task.name, grader="polyglot_javascript", test_files=["spec.js"]))
    titles = [f"case{i}" for i in range(case_count)]
    src = "import { foo } from './foo.js';\n" + "\n".join(f"test('{t}', () => foo());" for t in titles)
    (task / "hidden/spec.js").write_text(src, encoding="utf-8")
    (work / "foo.js").write_text("export function foo() {}", encoding="utf-8")
    limits = []

    def run(self, argv, cwd, stdin, timeout, **kw):
        limits.append(timeout)
        req = json.loads(stdin)
        if len(limits) % 2 or failure == "wall":
            return dict(timeout=True, wall=timeout, cpu=0.5, rc=-1, out="", err="")
        reply = dict(token=req["token"], case=req["case"], registered=titles, status="passed")
        cpu = None if failure == "no_cpu" and req["case"] == titles[0] else 1
        return dict(timeout=False, wall=2, cpu=cpu, rc=0, out=grade._JS_CASE_MARK + json.dumps(reply))

    monkeypatch.setattr(grade._LocalSession, "run", run)
    monkeypatch.delenv("DSHB_GRADE_TIME_SCALE", raising=False)
    score = grade.grade(str(task), str(work))
    assert limits == [15, 45] * case_count
    detail = score["detail"]
    assert score["pass"] is (failure is None)
    assert "protocol_errors" not in detail
    assert detail["timeout_rerun_count"] == case_count
    assert [r["case"] for r in detail["timeout_reruns"]] == titles
    for record in detail["timeout_reruns"]:
        assert record["first_timeout"] and record["first_wall_s"] == 15 and record["first_cpu_s"] == 0.5
        assert record["rerun_limit_s"] == 45 and record["rerun_timeout"] is (failure == "wall")
        assert record["rerun_wall_s"] == (45 if failure == "wall" else 2)
    if failure:
        assert detail["timeout"] is True and detail["case"] == titles[0]
        assert detail["timeout_count"] == (case_count if failure == "wall" else 1)
        assert detail["limit_s"] == 15
        assert detail["elapsed_s"] == (45 if failure == "wall" else 2)
        assert detail["cpu_s"] == (0.5 if failure == "wall" else None)
    else:
        assert not detail.get("timeout")


def _transfer(tmp_path, monkeypatch, quality):
    monkeypatch.setattr(exchange, "ROOT", tmp_path)
    task = tmp_path / "tasks/synthetic"
    _write(task / "task.json", dict(task_id=task.name, dimension="test", grader="self_json_strict", prompt="JSON"))
    _write(task / "hidden/expected.json", {"file": "result.json", "json": {"test": 1}})
    _write(tmp_path / "suites/agent-mini.json", {"task_ids": [task.name]})
    runs, output = tmp_path / "runs", tmp_path / "submission.zip"
    rid = "123456789abc"
    _write(runs / "_logs" / rid / "work/result.json", {"test": 1})
    row = dict(arm="std", rep=0, task_id=task.name, task_sha=exchange.catalog("agent-mini")[task.name][1],
               rid=rid, experiment={"id": "a" * 24}, status="ok", model="mock", wall_s=1, **quality)
    _write(runs / "attempts_std_r0.jsonl", row)
    info = dict(version="synthetic", commit="b" * 40, test_id="c" * 64)
    exchange.export(info, runs, "agent-mini", "std", None, 1, output)
    return exchange.load_submission(output, info)


@pytest.mark.parametrize("quality, flagged", [
    ({}, True), ({"unverified": False}, True), ({"resampled": 0}, True),
    ({"unverified": False, "resampled": 0}, False), ({"unverified": True, "resampled": 0}, True),
    ({"unverified": False, "resampled": 1}, True),
])
def test_exchange_preserves_unknown_quality(tmp_path, monkeypatch, quality, flagged):
    bundle = _transfer(tmp_path, monkeypatch, quality)
    scores = exchange.score(bundle, True, None)
    assert scores["flagged"] is flagged and bool(scores["quality_issues"]) is flagged
    assert scores["passed"] == scores["total"] == 1
    for key in ("unverified", "resampled"):
        entry = bundle[0]["entries"][0]
        assert (key in entry) == (key in quality)
        assert entry.get(key) == scores["entries"][0][key] == quality.get(key)


@pytest.mark.parametrize("quality", [
    {"unverified": None}, {"resampled": None}, {"unverified": 0}, {"resampled": False}, {"resampled": -1},
])
def test_exchange_rejects_invalid_explicit_quality(tmp_path, monkeypatch, quality):
    with pytest.raises(ValueError, match="复测标志"):
        _transfer(tmp_path, monkeypatch, quality)
    assert not (tmp_path / "submission.zip").exists()
