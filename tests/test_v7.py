"""Check the four published v7 tasks, their public inputs and grading fixtures."""
import ast
from math import comb
import csv
from fractions import Fraction
import json
from pathlib import Path
import sys
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
TASKS = ROOT / "tasks"
sys.path[:0] = [str(ROOT / "bench"), str(ROOT / "tools")]
import answers
import gen_v7_data
import prompting
import suites

IDS = suites.load_suite("agent-v7")["task_ids"]


def gold(tid):
    return json.loads(answers.hidden_from_pack(str(TASKS), tid)["expected.json"])["json"]


def records(tid, pattern):
    for path in (TASKS / tid / "workspace").glob(pattern):
        with path.open(encoding="utf-8-sig", newline="") as f:
            rows = csv.reader(f)
            next(rows)
            yield from rows


def test_roster_and_rotation(tmp_path):
    meta = [json.loads((TASKS / tid / "task.json").read_bytes()) for tid in IDS]
    assert {t["dimension"] for t in meta} == {"编程", "知识", "日常办公", "长任务注意力"}
    assert len({t["cluster"] for t in meta}) == len(meta) == 4
    assert all(t["role"] == "suite" and t["batch"] == "agent_v7" and t["timeout_s"] == 1800 for t in meta)
    assert [bool(prompting.revision(t)) for t in meta] == [False, True, True, False]
    for t in meta:
        if "revision_prompt" in t:
            first, second = prompting.render(t), prompting.revision(t)
            assert t["revision_prompt"] not in first
            assert "两轮" in second and "剩余的时间" in second
            assert "首稿和修订共用上述时限" in first
    generated = gen_v7_data.generate(tmp_path, 7101)
    assert generated == IDS[1:3]
    for tid in generated:
        for path in (tmp_path / tid).rglob("*"):
            if path.is_file() and "hidden" not in path.relative_to(tmp_path).parts:
                assert path.read_bytes() == (TASKS / path.relative_to(tmp_path)).read_bytes()
        assert gold(tid) == json.loads((tmp_path / tid / "hidden/expected.json").read_bytes())["json"]


def test_closing_from_receipts():
    tid = IDS[1]
    truth = gold(tid)
    packets = list(records(tid, "回执/*.csv"))
    paid = list(records(tid, "实付.csv"))
    previous = {s + "/" + order: list(map(int, a)) for s, order, *a in records(tid, "封账.csv")}
    for end, phase in [(20, "draft"), (28, "revision")]:
        if end == 28:
            packets.extend([["22", "N", "R002", "2", "O00", "10", "PAYBACK", "251", "-"],
                            ["26", "S", "R004", "2", "O00", "12", "VOID", "0", "-"]])
        current = {}
        for rec in sorted(packets, key=lambda r: int(r[3])):
            if int(rec[0]) <= end:
                current[rec[1], rec[2]] = rec
        lines, posting = {}, {}
        for s, order, gross, x, y, z, first in paid:
            name = s + "/" + order
            net = int(gross)
            available = {}
            rows = [r for r in current.values() if r[1] == s and r[4] == order]
            for row in sorted(rows, key=lambda r: (int(r[5]), r[2])):
                ref, op, n, link = row[2], row[6], int(row[7]), row[8]
                before = net
                if op == "PAYBACK" and n <= net:
                    net -= n
                    available[ref] = n
                if op == "RECALL":
                    net += available.pop(link, 0)
                lines[s + "/" + ref] = net - before
            weights = list(map(int, [x, y, z]))
            exact = [Fraction(n * net, sum(weights)) for n in weights]
            shares = list(map(int, exact))
            k = 2 if end == 28 and name == "W/O01" else "甲乙丙".index(first)
            while sum(shares) < net:
                shares[max([(k+i) % 3 for i in range(3)], key=lambda j: exact[j]-shares[j])] += 1
            posting[name] = [new-old for new, old in zip(shares, previous[name])]
            previous[name] = shares
        assert truth[phase]["posting"] == posting and truth[phase]["lines"] == lines
    assert truth["revision"]["changed"] == sorted(
        k for k in lines if lines[k] != truth["draft"]["lines"].get(k, 0))
    assert posting["W/O01"] == [1, -1, 0]
    assert lines["N/R001"] == -200 and lines["N/R002"] == -251 and lines["S/R004"] == 0
    assert "N/R034" not in truth["draft"]["lines"] and "N/R034" in lines


def test_clearance_evidence():
    tid = IDS[2]
    truth = gold(tid)
    cards = {(reel, int(slot)): key for key, reel, _, slot, *_ in records(tid, "底册.csv")}
    assert len(cards) == 30
    for pos, key in cards.items():
        reel, slot = pos
        sound = (slot % 2 == 0) == (reel in "DE")
        a, b = truth["draft"][key], truth["revision"][key]
        assert len(a) == 8 and len(b) == 9
        assert b[-1] == [i+1 for i in range(8) if a[i][0] != b[i][0]]
        for revised, matrix in enumerate((a, b[:8])):
            for idx, (decision, text, image, voice) in enumerate(matrix):
                assert (voice != "#00") == sound
                assert all(ref[1:] not in {"07", "24"} for ref in (text, image, voice))
                flags = text[0] + image[0] + voice[0]
                assert decision == (-1 if "-" in flags else 0 if "?" in flags else 1)
                if revised:
                    assert image != "-18"
                    if idx % 4 == 1:
                        assert image != "-20"
                    if idx in (0, 1) and slot == (2 if reel in "DE" else 1):
                        assert voice == ("+26" if idx == 0 else "-26")
    assert truth["draft"][cards["D", 4]][1][2] == "-20"
    assert truth["revision"][cards["D", 4]][1][2] == "+05"
    assert truth["revision"][cards["C", 3]][1][3] == "+16"
    assert truth["revision"][cards["A", 3]][1][3] == "-13"
    assert sum(len(x[-1]) for x in truth["revision"].values()) == 36


def test_gateway_diagnostic():
    # Run only the bundled reference implementation. Every single fault must
    # have its own first differing row, not merely a different final result.
    service = answers.hidden_from_pack(TASKS, IDS[0])["reference/gateway/service.py"]
    ref = {}
    exec(compile(service, "reference/gateway/service.py", "exec"), ref)
    initial, cap, events, expected = json.loads(ref["probes"]())
    assert 1 <= len(events) <= 24
    assert ref["replay"](initial, cap, events) == expected
    positions = set()
    for fault in range(1, 11):
        other = ref["simulate"](initial, cap, events, fault)
        positions.add(next(i for i, pair in enumerate(zip(expected, other)) if pair[0] != pair[1]))
    assert len(positions) == 10


def test_gateway_rejects_wrong_types_capacity_and_replay(monkeypatch):
    # Run the trusted fixtures only. The submitted sample also has to work on
    # the same gateway twice, independently of the diagnostic simulator.
    files = answers.hidden_from_pack(TASKS, IDS[0])
    gateway = ModuleType("gateway")
    exec(files["reference/gateway/service.py"], vars(gateway))
    monkeypatch.setitem(sys.modules, "gateway", gateway)
    tests = {}
    exec(files["tests/test_switchboard.py"], tests)
    replay = gateway.replay
    sample = gateway.probes()
    gateway.probes = lambda: sample
    tests["test_isolate_each_fault"]()
    with pytest.raises(AssertionError):
        tests["check_rows"]([[1.0, 0]], [[1, 0]])
    gateway.replay = lambda initial, cap, events: replay(initial, min(cap, 5), events)
    with pytest.raises(AssertionError):
        tests["test_rebind_full_depth"]()
    first = iter((json.loads(sample)[-1], []))
    gateway.replay = lambda *_: next(first)
    with pytest.raises(AssertionError):
        tests["test_isolate_each_fault"]()


def test_ring_counterfactual_and_exact_counts():
    # Inspect fixed input/output pairs without importing the solver.
    tests = answers.hidden_from_pack(TASKS, IDS[3])["tests/test_ring.py"]
    cases = {}
    for fn in ast.parse(tests).body:
        if isinstance(fn, ast.FunctionDef) and fn.name.startswith("test_"):
            calls = [stmt.value.args for stmt in fn.body]
            cases[fn.name] = [(ast.literal_eval(solve.args[0]), ast.literal_eval(expected))
                              for solve, expected in calls]
    assert len(cases) == 13
    [(sample, result)] = cases["test_job_identity"]
    assert [e[4] for e in sample["events"] if e[3] == "ADD"] == ["J03", "J3"]
    assert result["draft"]["chosen"] == [] and result["revision"]["chosen"] == ["X"]
    assert result["revision"]["first"] == {"S": ["T2", "J3", "J03"]}
    before, after = cases["test_rewire"]
    assert [before] == cases["test_ring"]
    assert before[0]["events"] == after[0]["events"]
    assert before[1]["draft"] == after[1]["draft"]
    first, second = before[1]["revision"], after[1]["revision"]
    assert first["chosen"] == second["chosen"] and (first["ways"], second["ways"]) == (2, 1)
    _, counts = cases["test_multiplicity"][0]
    assert counts["draft"]["ways"] == 45**16
    assert counts["revision"]["ways"] == comb(32, 16)
