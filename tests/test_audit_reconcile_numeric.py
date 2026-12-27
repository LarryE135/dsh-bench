"""Regression checks for the 2026-12-22 numeric grading and spreadsheet findings."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import grade  # noqa: E402


def _wb(path, cells):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Summary"
    for k, v in cells.items():
        ws[k] = v
    wb.save(path)


def _sheet_task(tmp_path, region, output):
    tdir, rdir = tmp_path / "task", tmp_path / "run"
    (tdir / "hidden").mkdir(parents=True)
    rdir.mkdir()
    _wb(tdir / "hidden" / "golden.xlsx", {"A1": 42, "B1": 17, "A2": "anchor", "B2": "anchor2", "C1": 0})
    _wb(rdir / "output.xlsx", output)
    task = {"task_id": "synthetic-cells", "grader": "ssb_cells", "answer_sheet": "Summary",
            "answer_position": region, "prompt": "synthetic"}
    return grade.g_ssb_cells(task, str(tdir), str(rdir))


@pytest.mark.parametrize("region", ["B1:A1", "A2:A1", "B1:A1,B1", "Summary!B1:A1"])
def test_ds03_reversed_range_is_not_a_full_score(tmp_path, region):
    score = _sheet_task(tmp_path, region, {"A1": 41, "B1": 17, "A2": "anchor", "B2": "anchor2"})
    assert score["pass"] is False and score["frac"] == 0.0
    assert "倒置范围" in score["detail"]["grader_error"]


def test_ds03_overlapping_ranges_score_unique_cells_once(tmp_path):
    wrong = {"A1": 41, "B1": 17, "A2": "anchor", "B2": "anchor2"}
    expected = {"A1": 42, "B1": 17, "A2": "anchor", "B2": "anchor2"}
    for ri, region in enumerate(("A1:B1", "A1:B1,B1", "A1:B1,A1", "A1:B1,A1:B1")):
        for passed, output in ((False, wrong), (True, expected)):
            score = _sheet_task(tmp_path / f"r{ri}-{passed}", region, output)
            assert score["pass"] is passed
            assert score["frac"] == (1.0 if passed else 0.5)
            assert score["detail"]["cells"] == 2
            assert len(score["detail"]["mismatches"]) == (0 if passed else 1)


def _json_case(tmp_path, grader, expected_literal, candidate_literal):
    tdir, rdir = tmp_path / "task", tmp_path / "run"
    (tdir / "hidden").mkdir(parents=True)
    rdir.mkdir()
    (tdir / "hidden" / "expected.json").write_text('{"file": "answers.json", "json": {"n": ' + expected_literal + "}}", encoding="utf-8")
    (rdir / "answers.json").write_text('{"n": ' + candidate_literal + "}", encoding="utf-8")
    return grader({}, str(tdir), str(rdir))


@pytest.mark.parametrize("grader", [grade.g_json_eq, grade.g_json_strict])
@pytest.mark.parametrize("expected,candidate", [
    ("42", "42"), ("42", "42.0"), ("42", "4.2e1"), ("42", "42.000"), ("0", "0.0"), ("0.1", "1e-1"),
    ("1.005", "1.005"), ("9007199254740993", "9007199254740993"), ("9007199254740993", "9007199254740993.0"),
])
def test_ds05_json_exact_equivalent_numbers_still_pass(tmp_path, grader, expected, candidate):
    assert _json_case(tmp_path, grader, expected, candidate)["pass"] is True


@pytest.mark.parametrize("grader", [grade.g_json_eq, grade.g_json_strict])
@pytest.mark.parametrize("expected,candidate", [
    ("42", "41.9999999999999999"), ("42", "42.0000000000000001"), ("1", "0.99999999999999999"),
    ("0", "1e-400"), ("0.1", "0.10000000000000001"),
    ("0.1", "0.1000000000000000055511151231257827021181583404541015625"),
    ("1.005", "1.00499999999999999"), ("9007199254740992", "9007199254740993.0"),
    ("9007199254740993", "9007199254740992.0"),
])
def test_ds05_json_rejects_binary_roundoff_and_underflow(tmp_path, grader, expected, candidate):
    score = _json_case(tmp_path, grader, expected, candidate)
    assert score["pass"] is False, (expected, candidate, score)


def _csv_case(tmp_path, numeric, expected, candidate):
    tdir, rdir = tmp_path / "task", tmp_path / "run"
    (tdir / "hidden").mkdir(parents=True)
    rdir.mkdir()
    spec = {"file": "out.csv", "header": ["v"], "rows": [[expected]], "ordered": True}
    if numeric is not None:
        spec["numeric"] = {"v": numeric}
    (tdir / "hidden" / "expected.json").write_text(json.dumps(spec), encoding="utf-8")
    (rdir / "out.csv").write_text("v\n" + candidate + "\n", encoding="utf-8")
    return grade.g_csv_rows({}, str(tdir), str(rdir))


@pytest.mark.parametrize("expected,candidate", [("1.004", "1.004"), ("007.50", "007.50"), ("abc", "abc"), ("1.000", "1.000")])
def test_ds06_undeclared_columns_are_text_and_exact_values_pass(tmp_path, expected, candidate):
    assert _csv_case(tmp_path, None, expected, candidate)["pass"] is True


@pytest.mark.parametrize("expected,candidate", [
    ("1.004", "1.001"), ("1.004", "1.0"), ("1.000", "1.004"), ("007.50", "7.50"), ("1.004", "1.00"),
])
def test_ds06_text_rounding_is_not_accepted(tmp_path, expected, candidate):
    assert _csv_case(tmp_path, None, expected, candidate)["pass"] is False


@pytest.mark.parametrize("numeric,expected,candidate", [
    ({"decimals": 2}, "42.00", "42.00"), ({"decimals": 2}, "42.00", "42.0"), ({"decimals": 2}, "42.00", "42"),
    ({"decimals": 2}, "42.00", "42.004"), ({"decimals": 2}, "42.00", "42.001"), ({"decimals": 2}, "42.00", "41.999"),
    ({"decimals": 2}, "42.00", "421e-1"), ({"decimals": 2}, "42.00", "+42.00"),
    ({"decimals": 0}, "42", "42.0"), ({"decimals": 0}, "42", "42.00"), ({"decimals": 0}, "42", "042"),
    ({"decimals": 0}, "-12", "-12"), ({"decimals": 2}, "-12.50", "-12.50"),
    ({"decimals": 2}, "9007199254740993.00", "9007199254740993.00"),
])
def test_ds06_declared_numeric_columns_enforce_exact_decimal_scale(tmp_path, numeric, expected, candidate):
    score = _csv_case(tmp_path, numeric, expected, candidate)
    assert score["pass"] is (expected == candidate), (numeric, expected, candidate, score)


def test_ds06_invalid_numeric_metadata_is_grader_fault_not_candidate_zero(tmp_path):
    score = _csv_case(tmp_path, {"decimals": 2}, "42.0", "42.0")
    assert score["pass"] is False and "grader_error" in score["detail"]
    score = _csv_case(tmp_path / "badrule", {"v": True}, "42.00", "42.00")
    assert score["pass"] is False and "grader_error" in score["detail"]


def test_ds06_generators_embed_numeric_scale_metadata():
    tools = str(ROOT / "tools")
    if tools not in sys.path:
        sys.path.insert(0, tools)
    import random
    import gen_selfmade
    import gen_plugin_suite
    rng = random.Random(20261222)
    for fn in (gen_selfmade.o_region, gen_selfmade.o_invoices, gen_plugin_suite.pipe_logagg, gen_plugin_suite.pipe_reconcile):
        exp = fn(rng)[2]
        assert exp.get("numeric"), fn.__name__
        assert all(isinstance(v.get("decimals"), int) for v in exp["numeric"].values())
    assert gen_selfmade.o_dedupe(rng)[2]["numeric"] == {}
    assert gen_plugin_suite.pipe_cfgdiff(rng)[2]["numeric"] == {}


def test_ds11_in_margin_clipped_simulation_is_labelled_power(tmp_path):
    f = tmp_path / "results_std_r0.jsonl"
    samples = []
    for i in range(20):
        for rep in range(100):
            samples.append({"arm": "std", "task_id": f"T{i}", "task_sha": "v1", "rep": rep, "rid": f"{i}-{rep}",
                            "ts": rep + 1, "graded_at": rep + 1, "status": "ok", "graded": True,
                            "frac": 0, "pass": False, "unverified": False, "resampled": 0})
    f.write_text("".join(json.dumps(x) + "\n" for x in samples), encoding="utf-8")
    p = subprocess.run([sys.executable, "-X", "utf8", str(BENCH / "sample_size.py"), "--pre", str(f), "--sims", "4000"],
                       capture_output=True, encoding="utf-8", errors="replace", timeout=60)
    assert p.returncode == 0, p.stderr
    assert "实际平均仅掉 0.495" in p.stdout and "0.95975" in p.stdout
    tail = p.stdout[p.stdout.index("实际平均仅掉"):]
    assert "能证明非劣效的把握（功效；不是误判率）" in tail
    assert "被误判为" not in tail
