"""Regression coverage for grading, provenance and paired reporting."""
import gzip
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
import sys
import threading
from types import SimpleNamespace
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import analyze
import answers
import bench
import events
import external_suite
import grade
import scorecard
import selftest
import suites
import usage_proxy


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def rows(path, records):
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def cli(script, *args, expected=0):
    p = subprocess.run([sys.executable, str(BENCH / script), *map(str, args)],
                       capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == expected, (p.stdout, p.stderr)
    return p


def row(arm, tid, rep=0, **extra):
    rid = f"{arm}-{tid}-{rep}"
    return dict({"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True,
                 "ts": 1, "pass": True, "status": "ok", "wall_s": 1, "dimension": "audit",
                 "detail": {}, "task_sha": "v1"}, **extra)


def usage(r, tokens):
    return {"tag": r["tag"], "status": 200, "prompt_tokens": tokens, "completion_tokens": 0}


def report(tmp):
    path = tmp / "report.json"
    cli("analyze.py", "--runs", tmp, "--json-out", path)
    return read(path)


@pytest.fixture
def office(tmp_path):
    td = tmp_path / "suite" / "O01"
    (td / "inputs").mkdir(parents=True)
    (td / "prompt.md").write_text("Deliver out.csv", encoding="utf-8")
    write(td / "task_manifest.json", {"task_id": "O01", "pass_q_min": 80,
                                      "outputs": {"out.csv": {"headers": ["id"]}}})
    return td


def grader(score, rc=0):
    return [sys.executable, "-c", f"import sys; open(sys.argv[1], 'w').write({json.dumps(score)!r}); raise SystemExit({rc})", "{result_file}"]


def test_office_migration_threshold_and_recovery(office, tmp_path):
    task = external_suite.load_task_dir(str(office))
    old = external_suite.task_fingerprint(task, str(office), legacy_grader="office_structural")
    current = external_suite.task_fingerprint(task, str(office))
    assert current != old
    attempt = row("std", "O01", task_sha=old, unverified=False, resampled=0)
    work = tmp_path / "_logs" / attempt["rid"] / "work"
    work.mkdir(parents=True)
    rows(tmp_path / "attempts_std_r0.jsonl", [attempt])
    args = ("--tasks", office.parent, "--runs", tmp_path, "--grader-cmd")
    f = tmp_path / "results_std_r0.jsonl"
    cli("grade_runs.py", *args, json.dumps(grader({"pass": True}, 2)), expected=1)
    assert "grader_error" in read(f)["detail"]
    assert not report(tmp_path)["overview"]
    cli("grade_runs.py", *args, json.dumps(grader({"valid": True, "Q": 79})))
    assert not read(f)["pass"] and read(f)["task_sha"] == current
    cli("grade_runs.py", *args, json.dumps(grader({"valid": True, "Q": 80})), "--regrade")
    assert read(f)["pass"]
    analyze.load(tmp_path, analyze.PRICE_DEFAULT, scope=analyze.report_scope(tasks_dir=office.parent))
    assert not analyze.EVIDENCE_CONFLICTS
    assert analyze.VERSIONED["std"][("O01", current, 0)]["pass"]
    expected = {"O01": (current, [True])}
    assert analyze.pre_pass_rates(tmp_path) == expected
    cli("sample_size.py", "--pre", tmp_path, "--sims", "2")
    # 早期成绩没有迁移凭证。实际题库能复算时，功效估计和难度权重仍可读取。
    old_result = read(f)
    assert old_result.pop("task_sha_alias") == {"original": old, "canonical": current}
    write(f, old_result)
    with pytest.raises(SystemExit):
        analyze.pre_pass_rates(tmp_path)
    scope = analyze.report_scope(tasks_dir=office.parent)
    assert analyze.pre_pass_rates(tmp_path, accepted_shas=scope.accepted_shas) == expected
    cli("sample_size.py", "--pre", tmp_path, "--suite-dir", office.parent, "--sims", "2")
    cli("scorecard.py", "--runs", tmp_path, "--suite-dir", office.parent, "--weighting", "difficulty",
        "--pre", tmp_path, "--out", tmp_path / "card")
    rows(tmp_path / "attempts_std_r0.jsonl", [dict(attempt, task_sha="unrelated")])
    analyze.load(tmp_path, analyze.PRICE_DEFAULT, scope=analyze.report_scope(tasks_dir=office.parent))
    assert "task_sha" in analyze.EVIDENCE_CONFLICTS[0]["kinds"]
    with pytest.raises(SystemExit):
        analyze.pre_pass_rates(tmp_path, accepted_shas=scope.accepted_shas)


@pytest.mark.parametrize("prefix", ["office-self-minutes-", "office-self-budget-"])
@pytest.mark.parametrize("index", [0, 1])
def test_office_deliverables(prefix, index, tmp_path):
    td = ROOT / "tasks" / f"{prefix}{index}"
    work = tmp_path / "work"
    shutil.copytree(td / "workspace", work)
    with answers.view(str(td)) as view:
        assert selftest.oracle(read(td / "task.json"), view, str(work))
    assert grade.grade(str(td), str(work))["pass"]
    if "minutes" in prefix:
        dest = work / "todo.json"
        items = read(dest)
        for item in items:
            item["task"] = "x"
        write(dest, items)
    else:
        from openpyxl import load_workbook
        dest = work / "budget.xlsx"
        wb = load_workbook(dest)
        ws = wb["Summary"]
        ws.cell(ws.max_row, 1).value = None
        wb.save(dest)
        wb.close()
    assert not grade.grade(str(td), str(work))["pass"]


def test_cluster_snapshot_model_and_health(tmp_path):
    std = row("std", "T", cluster="template", model="A")
    ptc = row("ptc", "T", cluster="template", model="A")
    shared = [std, ptc, row("std", "U", cluster="template", model="A"),
              row("ptc", "U", cluster="template", model="A")]
    rows(tmp_path / "results_sample.jsonl", shared + [row("std", "flagged", leak_suspect=True)])
    r = report(tmp_path)
    assert r["meta"]["model"] == "A" and r["paired"][0]["n_clusters"] == 1
    health = next(h for h in r["health"] if h["arm"] == "std")
    assert health["leak_suspect"] == 1 and health["blocked"] == 0
    dest = tmp_path / "snap.json"
    def freeze():
        cli("snapshot.py", "--runs", tmp_path, "--arm", "std", "--out", dest)
        return read(dest)
    first = freeze()
    assert all(x["cluster"] == "template" and x["model"] == "A" for x in first["records"])
    assert first["suite_sha256"] == freeze()["suite_sha256"]
    rows(tmp_path / "results_sample.jsonl", [dict(x, task_sha="v2") for x in shared])
    assert first["suite_sha256"] != freeze()["suite_sha256"]


def test_interim_counts_selected_graded_pairs(tmp_path):
    tids = suites.load_suite("quick")["task_ids"]
    cfg = {"stages": {"stage1": {"arms": ["std", "ptc"]}}}
    samples = [row(a, t) for a in ("std", "ptc") for t in [tids[0], "outside"]]
    samples.append(row("std", tids[1], detail={"grader_error": "offline"}))
    samples.append(row("ptc", tids[1]))
    rows(tmp_path / "results_sample.jsonl", samples)
    assert bench.paired_task_count(cfg, str(tmp_path), "quick") == 1


def test_cache_and_zero_denominator(tmp_path):
    assert analyze.parse_usage_tokens({"prompt_tokens": 100, "prompt_cache_miss_tokens": 20,
                                       "completion_tokens": 0}) == (80, 20, 0)
    std, ptc = row("std", "T"), row("ptc", "T")
    rows(tmp_path / "results_log.jsonl", [std, ptc])
    rows(tmp_path / "usage_log.jsonl", [usage(std, 0), usage(ptc, 100)])
    pair = report(tmp_path)["paired"][0]
    assert pair["tok_ratio"] is None and pair["cost_ratio"] is None


@pytest.mark.parametrize("bad_usage", [
    dict(prompt_tokens=10, completion_tokens=2, prompt_cache_hit_tokens="5"),
    dict(prompt_tokens=10, completion_tokens=2, prompt_tokens_details={"cached_tokens": "5"}),
    dict(prompt_tokens=10, completion_tokens=2, prompt_tokens_details="invalid"),
    dict(input_tokens=10, output_tokens=2, cache_creation=[]),
    dict(input_tokens=10, output_tokens=2, cache_creation={"ephemeral_1h_input_tokens": -1}),
    dict(input_tokens=10, output_tokens=2, cache_creation={"ephemeral_5m_input_tokens": True}),
])
def test_proxy_cannot_turn_invalid_cache_counts_into_verified_cost(bad_usage):
    acc = {}
    usage_proxy.extract_usage({"usage": bad_usage}, acc)
    assert analyze.usage_token_counts(acc) is None


def test_anthropic_cache_writes_survive_aggregation_and_snapshot_repricing(tmp_path):
    std, ptc = row("std", "T"), row("ptc", "T")
    rows(tmp_path / "results_log.jsonl", [std, ptc])
    rows(tmp_path / "usage_log.jsonl", [
        {"tag": std["tag"], "input_tokens": 1_000_000, "output_tokens": 0},
        {"tag": ptc["tag"], "input_tokens": 0, "output_tokens": 0,
         "cache_creation_input_tokens": 1_000_000,
         "cache_creation": {"ephemeral_5m_input_tokens": 600_000, "ephemeral_1h_input_tokens": 400_000}},
        {"tag": ptc["tag"], "input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 1_000_000},
    ])
    cfg = ROOT / "configs" / "anthropic.example.json"
    dest = tmp_path / "report.json"
    cli("analyze.py", "--runs", tmp_path, "--config", cfg, "--json-out", dest)
    report_data = read(dest)
    pair = report_data["paired"][0]
    assert pair["tok_ratio"] == 2
    assert pair["cost_ratio"] == 2.8
    assert pair["cost_nocache_ratio"] == 2
    snap_path = tmp_path / "snapshot.json"
    cli("snapshot.py", "--runs", tmp_path, "--arm", "ptc", "--config", cfg, "--out", snap_path)
    snap = read(snap_path)
    use = snap["records"][0]["usage"]
    assert (use["miss"], use["write_5m"], use["write_1h"], use["first_prompt"]) == (0, 1_600_000, 400_000, 1_000_000)
    new_price = dict(snap["pricing"], cache_write_1h=10)
    repriced, note, recorded = analyze.reprice_snapshot(snap, {("T", "v1", 0): snap["records"][0]}, new_price, "$")
    assert note and recorded == 8.4
    assert repriced[("T", "v1", 0)]["usage"]["cost"] == 10


@pytest.mark.parametrize("stream", [False, True])
def test_usage_proxy_relays_and_accounts_for_gzip(tmp_path, stream, monkeypatch):
    message = {"type": "message", "model": "test-model", "usage": {
        "input_tokens": 4, "cache_creation_input_tokens": 3,
        "cache_creation": {"ephemeral_5m_input_tokens": 1, "ephemeral_1h_input_tokens": 2},
    }}
    prefix = b"data: " + json.dumps({"type": "message_start", "message": message}).encode() + b"\n\n"
    suffix = b'data: {"type":"message_delta","usage":{"output_tokens":5}}\n\n'
    if stream:
        encoder = zlib.compressobj(wbits=16 + zlib.MAX_WBITS)
        first = encoder.compress(prefix) + encoder.flush(zlib.Z_SYNC_FLUSH)
        rest = encoder.compress(suffix) + encoder.flush()
        decoded = prefix + suffix
    else:
        message["usage"]["output_tokens"] = 5
        decoded = json.dumps(message).encode()
        first, rest = gzip.compress(decoded), b""
    proceed = threading.Event()

    class Upstream(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(first) + len(rest)))
            self.end_headers()
            self.wfile.write(first)
            self.wfile.flush()
            if rest and proceed.wait(10):
                self.wfile.write(rest)

    log = tmp_path / "usage.jsonl"
    monkeypatch.setattr(usage_proxy.Server, "daemon_threads", False)
    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as upstream:
        thread = threading.Thread(target=upstream.serve_forever, daemon=True)
        thread.start()
        proxy = usage_proxy.start(0, str(log), f"http://127.0.0.1:{upstream.server_port}")
        conn = http.client.HTTPConnection("127.0.0.1", proxy.server_port, timeout=6)
        try:
            conn.request("GET", "/test", headers={"Connection": "close"})
            response = conn.getresponse()
            assert response.getheader("Content-Encoding") == "gzip"
            initial = response.read(len(first))
            assert initial == first
            proceed.set()
            assert gzip.decompress(initial + response.read()) == decoded
        finally:
            proceed.set()
            conn.close()
            proxy.shutdown()
            proxy.server_close()
            upstream.shutdown()
            thread.join()
    result = read(log)
    assert result["input_tokens"] == 4 and result["output_tokens"] == 5
    assert result["cache_creation"] == message["usage"]["cache_creation"]
    assert result["resp_model"] == "test-model"


def test_multiarm_scorecard_coverage(tmp_path):
    shared = [row(a, t) for a in ("std", "ptc", "third") for t in ("know-one", "O01")]
    extra = [row(a, "know-extra") for a in ("std", "ptc")]
    rows(tmp_path / "results_log.jsonl", shared + extra)
    rows(tmp_path / "usage_log.jsonl", [usage(r, 100) for r in shared if r["arm"] != "third"]
         + [usage(extra[0], 100), usage(extra[1], 900)])
    cli("scorecard.py", "--runs", tmp_path, "--out", tmp_path / "card")
    card = read(tmp_path / "card.json")
    assert sum(card["result"]["n_items"].values()) == 2
    assert {k: card["cost"]["ptc"][k] for k in ("cost_ratio", "value_index", "n_items")} == {"cost_ratio": 1, "value_index": None, "n_items": 2}
    assert card["cost"]["ptc"]["cost_ci"] is None and "ptc" in card["design_issues"]
    md = (tmp_path / "card.md").read_text(encoding="utf-8")
    assert "| 费用比（÷标准） | | 1.00 | 1.00 | - |" in md


def test_partial_repeats_hide_value_index_even_if_one_item_is_billable(tmp_path):
    records = [row(a, t) for a in ("std", "ptc") for t in ("know-one", "know-two")]
    records.append(row("ptc", "know-one", rep=1))
    rows(tmp_path / "results_log.jsonl", records)
    rows(tmp_path / "usage_log.jsonl", [usage(r, 100) for r in records])
    cli("scorecard.py", "--runs", tmp_path, "--out", tmp_path / "card")
    card = read(tmp_path / "card.json")
    assert {k: card["cost"]["ptc"][k] for k in ("cost_ratio", "value_index", "n_items")} == {"cost_ratio": 1, "value_index": None, "n_items": 1}
    assert card["cost"]["ptc"]["cost_ci"] is None and "ptc" in card["design_issues"]


def test_bootstrap_percentiles_include_upper_tail_of_small_samples():
    assert scorecard._quantiles([4, 3, 1, 2], .95) == (1, 4)
    assert analyze.bootstrap([0], lambda _, seq=iter([4, 3, 1, 2]): next(seq), n=4) == (1, 4)
    assert analyze.bootstrap_clusters([[(1, 0)], [(0, 1)]], n=4, seed=1) == (-100, 100)


@pytest.mark.parametrize("marker,recovered", [(True, False), (False, True), (True, True)])
def test_log_failure_is_not_an_extra_request_or_verified_cost(tmp_path, marker, recovered):
    bad, good = row("std", "bad"), row("std", "good")
    rows(tmp_path / "results_log.jsonl", [bad, good])
    rows(tmp_path / "usage_main.jsonl", [usage(good, 100), usage(bad, 100)])
    if marker:
        rows(tmp_path / "usage_main.jsonl.errors.jsonl", [{"tag": bad["tag"], "status": 502, "error": "disk"}])
    if recovered:
        rows(tmp_path / "usage_recovered_main.jsonl", [dict(usage(bad, 25), log_write_failed="disk")])
    records = analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)["std"]
    assert not records[("good", 0)]["usage_missing"]
    failed = records[("bad", 0)]
    assert failed["usage"]["requests"] == 1 + int(recovered)
    assert failed["usage"].get("upstream_errors", 0) == 0
    assert failed["usage_missing"]


def test_failed_upstream_is_recorded_even_if_client_left(monkeypatch):
    srv = SimpleNamespace(tag="initial", upstream="http://localhost")
    recorded = []

    def read_body(n):
        srv.tag = "next"
        return b"{}"

    def disconnect(*args, **kwargs):
        raise ConnectionResetError()

    monkeypatch.setattr(http.client.HTTPConnection, "request", disconnect)
    handler = SimpleNamespace(server=srv, headers={"Content-Length": "2"}, path="/messages",
                              rfile=SimpleNamespace(read=read_body), send_response=disconnect,
                              _account=recorded.append)
    try:
        usage_proxy.H._forward(handler, "POST")
    except ConnectionResetError:
        pass
    assert len(recorded) == 1
    assert recorded[0]["tag"] == "initial" and recorded[0]["status"] == 502
    assert recorded[0]["dur_s"] >= 0


def test_calibration_incomplete_and_external(tmp_path, monkeypatch):
    import grade_runs

    td = tmp_path / "tasks" / "T"
    td.mkdir(parents=True)
    write(td / "task.json", {"task_id": "T", "source": "audit", "role": "main", "grader": "exact_int"})
    log = tmp_path / "results_std_r0.jsonl"
    one = row("std", "T")
    rows(log, [one, one])
    out = tmp_path / "out.json"
    args = ("--tasks", td.parent, "--runs", tmp_path, "--apply", "--out", out)
    cli("calibrate.py", *args, expected=2)
    assert not out.exists() and read(td / "task.json")["role"] == "main"
    rows(log, [one, row("std", "T", 1)])
    cli("calibrate.py", *args, expected=2)
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(td)))
    valid = [dict(r, task_sha=sha, unverified=False, resampled=0, grading_id=grade_runs._expected_grading_id(td),
                  host="linux", model="m", experiment={"id": "pre", "model": "m"}) for r in [one, row("std", "T", 1)]]
    rows(log, valid)
    rows(tmp_path / "usage_std.jsonl", [dict(usage(r, 10), resp_model="m") for r in valid])
    cli("calibrate.py", *args)
    assert read(out)["final"] == [{"task_id": "T", "layer": "easy"}]
    monkeypatch.setattr(bench, "cfg_load", lambda: {"suite_dir": str(tmp_path / "external")})
    assert bench.cmd_calibrate(SimpleNamespace(dry=False)) == 2


def test_multiframe_events(tmp_path, monkeypatch):
    zstd = pytest.importorskip("zstandard")
    monkeypatch.setitem(sys.modules, "compression", None)
    compressed = zstd.ZstdCompressor()
    path = tmp_path / "events.jsonl.zstd"
    path.write_bytes(b"".join(compressed.compress((json.dumps({"i": i}) + "\n").encode())
                              for i in range(3)))
    assert [r["i"] for r in events.iter_jsonl(str(path))] == [0, 1, 2]


def test_missing_zstd_decoder_preserves_plain_event_fallback(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "compression", None)
    monkeypatch.setitem(sys.modules, "zstandard", None)
    session = tmp_path / "session"
    session.mkdir()
    (session / "v4.jsonl.zstd").write_bytes(b"compressed placeholder")
    summary = events.summarize_run(None, session)
    assert summary["source"] == "none"
    assert summary["event_read_errors"] == {"session/v4.jsonl.zstd": "missing_zstd_decoder"}
    plain = tmp_path / "events.jsonl"
    rows(plain, [{"type": "tool_result", "toolName": "read", "durationMs": 20}])
    summary = events.summarize_run(plain, session)
    assert summary["source"] == "events"
    assert summary["tool_stats"]["read"]["dur_ms"] == 20
    assert analyze.diagnostics({0: {"events": summary}})["event_read_errors"] == {"missing_zstd_decoder": 1}


@pytest.mark.parametrize("with_id", [False, True])
def test_completed_tool_calls_are_removed_from_both_matchers(with_id):
    original = {"type": "tool_call", "callId": "1", "toolName": "read"}
    matched = {"type": "tool_result", "durationMs": 100, "toolName": "read"}
    if with_id:
        matched["callId"] = "1"
    subsequent = {"type": "tool_result", "durationMs": 200, "toolName": "fl_bash"}
    if not with_id:
        subsequent["callId"] = "1"
    streams = [[original, matched, subsequent]]
    if with_id:
        streams.append([original, subsequent, matched])
    for stream in streams:
        stats = events.analyze_events(stream)["tool_stats"]
        assert (stats["read"]["calls"], stats["read"]["dur_ms"]) == (1, 100)
        assert (stats["fl_bash"]["calls"], stats["fl_bash"]["dur_ms"]) == (1, 200)


def test_model_change_requires_new_attempt_and_preserves_attribution(tmp_path, monkeypatch):
    import run_bench

    td = tmp_path / "suite" / "T"
    (td / "workspace").mkdir(parents=True)
    write(td / "task.json", {"task_id": "T", "grader": "exact_int", "source": "audit",
                             "dimension": "audit", "prompt": "1+1"})
    task = external_suite.load_task_dir(str(td))
    historical = row("std", "T", model="A", task_sha=external_suite.task_fingerprint(task))
    rows(tmp_path / "attempts_std_r0.jsonl", [historical])
    cfg = {"seed": 1, "model": "B", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "work"),
           "state_root": str(tmp_path / "state"), "arms": {"std": {"profile": "p", "patches": []}}}
    monkeypatch.setattr(run_bench, "tag", lambda *args: None)
    monkeypatch.setattr(run_bench.isolation, "clean_env", lambda *args: {})
    assert run_bench.run_slot(cfg, "std", [0], "all", str(td.parent), str(tmp_path), 1, dry_run=True) == 1
    rows(tmp_path / "results_log.jsonl", [historical])
    write(tmp_path / "cfg.json", cfg)
    cli("analyze.py", "--config", tmp_path / "cfg.json", "--runs", tmp_path, "--json-out", tmp_path / "r.json")
    assert read(tmp_path / "r.json")["meta"]["model"] == "A"


def test_upstream_change_requires_new_attempt(tmp_path, monkeypatch):
    import run_bench

    td = tmp_path / "suite" / "T"
    (td / "workspace").mkdir(parents=True)
    write(td / "task.json", {"task_id": "T", "grader": "exact_int", "source": "audit",
                             "dimension": "audit", "prompt": "1+1"})
    cfg = {"seed": 1, "model": "same-model", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "work"),
           "state_root": str(tmp_path / "state"), "arms": {"std": {"profile": "p", "patches": []}}}
    original = run_bench.prepare_experiment(dict(cfg, upstream="https://old.example"))
    changed = run_bench.prepare_experiment(dict(cfg, upstream="https://new.example"))
    assert original["_experiment"]["id"] != changed["_experiment"]["id"]
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(td)))
    rows(tmp_path / "attempts_std_r0.jsonl", [row("std", "T", task_sha=sha, experiment=original["_experiment"])])
    monkeypatch.setattr(run_bench, "tag", lambda *args: None)
    assert run_bench.run_slot(original, "std", [0], "all", str(td.parent), str(tmp_path), 1, dry_run=True) == 0
    assert run_bench.run_slot(changed, "std", [0], "all", str(td.parent), str(tmp_path), 1, dry_run=True) == 1


def test_smoke_checks_each_served_model(tmp_path, monkeypatch):
    import run_bench

    out = tmp_path / "runs_smoke"
    out.mkdir()
    task_dir = tmp_path / "tasks" / "T"
    task_dir.mkdir(parents=True)
    write(task_dir / "task.json", {"task_id": "T", "grader": "exact_int"})
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(task_dir)))
    experiment = {"id": "current"}
    # 审计 RT-01：真实运行记录都带宿主捕获的 events 汇总（source=events）；smoke 工具面只认它，不认 session。
    records = [row(a, "T", task_sha=sha, experiment=experiment, events={"source": "events"}) for a in ("std", "ptc")]
    rows(out / "results_runs.jsonl", records)
    cfg = {"model_version_expected": "expected", "smoke_tasks": ["T"], "seed": 1,
           "arms": {"std": {"proxy_port": 8701}, "ptc": {"proxy_port": 8702}},
           "_experiment": experiment}
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(task_dir.parent))
    monkeypatch.setattr(bench, "CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench, "run_slots", lambda *args, **kwargs: True)
    opts = SimpleNamespace(arms=None, no_gate=True)
    for model, expected_rc in [("other", 1), ("expected", 0)]:
        rows(out / "usage_log.jsonl", [dict(usage(records[0], 10), resp_model="expected"),
                                       dict(usage(records[1], 10), resp_model=model)])
        assert bench.cmd_smoke(opts) == expected_rc
    cfg["arms"]["ptc"]["expect"] = {"toolsAny": ["read"]}
    old = dict(records[1], rid="old", experiment={"id": "old"})
    rows(out / "_map.jsonl", [old, records[1]])
    for r, tool in ((old, "read"), (records[1], "fl_bash")):
        log = out / "_logs" / r["rid"] / "events.jsonl"
        log.parent.mkdir(parents=True)
        rows(log, [{"toolName": tool}])
    assert bench.cmd_smoke(opts) == 1


def test_nondefault_pilot_arm(tmp_path, monkeypatch):
    tasks = tmp_path / "tasks"
    (tasks / "T").mkdir(parents=True)
    write(tasks / "T" / "task.json", {"task_id": "T", "role": "main", "source": "audit"})
    cfg = {"base_arm": "alt", "arms": {"alt": {"proxy_port": 8701}}, "pre_repeats": 2, "seed": 1}
    scheduled = []
    def schedule(cfg, plan, *args, **kwargs):
        scheduled.extend(plan)
        return True
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(tasks))
    monkeypatch.setattr(bench, "cfg_load", lambda: cfg)
    monkeypatch.setattr(bench, "run_slots", schedule)
    assert bench.cmd_pre(SimpleNamespace(slots=1, no_gate=True)) == 0
    assert scheduled == [("alt", [0, 1])]
    assert bench.cmd_calibrate(SimpleNamespace(dry=False)) == 2


def test_legacy_regrade_remains_pending_after_exception(office, tmp_path, monkeypatch):
    import grade_runs

    manifest = office / "task_manifest.json"
    write(manifest, dict(read(manifest), grader_cmd=grader({"valid": True, "Q": 100}), grader_version="fixture-1"))
    att = row("std", "O01")
    del att["task_sha"]
    (tmp_path / "_logs" / att["rid"] / "work").mkdir(parents=True)
    dest = tmp_path / "results_std_r0.jsonl"
    rows(dest, [att])
    args = ("--tasks", office.parent, "--runs", tmp_path, "--legacy-unhashed", "include")
    cli("grade_runs.py", *args, "--regrade", "--docker", expected=2)
    assert read(dest) == att
    assert not list(tmp_path.glob("_regrade_backup_*"))
    def interrupted(*args, **kwargs):
        raise RuntimeError("grader unavailable")
    with monkeypatch.context() as m:
        m.setattr(sys, "argv", ["grade_runs.py", *map(str, args), "--regrade", "--host"])
        m.setattr(grade_runs, "grade_one", interrupted)
        assert grade_runs.main() == 1
    assert read(next(tmp_path.glob("_regrade_backup_*/results_std_r0.jsonl"))) == att
    cli("grade_runs.py", *args)
    result = read(dest)
    assert result["rid"] == att["rid"] and result["pass"] and result["detail"]["Q"] == 100
    cli("grade_runs.py", *args)
    assert read(dest) == result


def test_grade_lock_prevents_a_second_process_from_entering(tmp_path):
    import grade_runs

    cmd = [sys.executable, "-c",
           "import sys; from grade_runs import grade_lock\nwith grade_lock(sys.argv[1]): print('acquired')",
           str(tmp_path)]
    with grade_runs.grade_lock(str(tmp_path)):
        other = subprocess.run(cmd, cwd=BENCH, capture_output=True, timeout=10)
        assert other.returncode != 0 and not other.stdout
    after = subprocess.run(cmd, cwd=BENCH, capture_output=True, timeout=10)
    assert after.returncode == 0 and after.stdout.strip() == b"acquired"


@pytest.mark.parametrize("script,output_arg", [("analyze.py", "--json-out"), ("scorecard.py", "--out")])
def test_report_rejects_wrong_baseline_arm(tmp_path, script, output_arg):
    rows(tmp_path / "results_live.jsonl", [row("std", "T"), row("ptc", "T")])
    snap = tmp_path / "snap.json"
    cli("snapshot.py", "--runs", tmp_path, "--arm", "ptc", "--out", snap)
    result = cli(script, "--runs", tmp_path, "--base", "std", "--baseline", snap,
                 output_arg, tmp_path / "rejected", expected=1)
    assert "ptc" in result.stderr and "std" in result.stderr
    assert not list(tmp_path.glob("rejected*"))


def test_report_uses_frozen_baseline_before_selecting_the_live_experiment(tmp_path):
    current = {"id": "current", "environment_id": "env"}
    rows(tmp_path / "results_std.jsonl", [row("std", "T", experiment=current)])
    snap = tmp_path / "snap.json"
    cli("snapshot.py", "--runs", tmp_path, "--arm", "std", "--out", snap)
    historical = {"id": "previous", "environment_id": "other"}
    rows(tmp_path / "results_std.jsonl", [row("std", "T", experiment=historical)])
    rows(tmp_path / "results_ptc.jsonl", [row("ptc", "T", experiment=current)])
    dest = tmp_path / "report.json"
    cli("analyze.py", "--runs", tmp_path, "--baseline", snap, "--json-out", dest)
    summary = read(dest)
    assert summary["meta"]["experiment"] == "current"
    assert summary["paired"][0]["n_items"] == 1


def test_power_follows_arm_design_and_confidence(tmp_path):
    path = tmp_path / "results_sample.jsonl"
    data = [row(arm, f"T{i:02}", rep, **{"pass": bool(rep)}) for arm in ("std", "ptc")
            for i in range(30) for rep in range(2)]
    rows(path, data)
    power = report(tmp_path)["power"]
    assert (power["conf"], power["power"], power["reps"]) == (.95, .09, 2)
    output = tmp_path / "interim.json"
    cli("analyze.py", "--runs", tmp_path, "--conf", ".99", "--json-out", output)
    assert read(output)["power"]["power"] == .04
    renamed = []
    for arm in ("alpha", "zeta"):
        rows(path, data + [row(arm, "T00", rep) for rep in range(5)] + [row(arm, "T01")])
        result = report(tmp_path)
        estimates = {p["arm"]: p["power"] for p in result["paired"]}
        assert result["power"] is None and estimates["ptc"] == power
        actual = estimates[arm]
        assert actual["arm"] == arm and actual["base"] == "std" and actual["n_items"] == 2
        assert actual["reps"] is None and actual["arm_reps_range"] == [1, 5]
        assert actual["base_reps_range"] == [2, 2]
        renamed.append(actual["power"])
    assert renamed[0] == renamed[1]


def test_dsh_version_follows_selected_runs(tmp_path, monkeypatch):
    import snapshot
    archive = tmp_path / "archive"
    archive.mkdir()
    rows(archive / "results_sample.jsonl", [row("std", "T")])
    cfg = tmp_path / "config.json"
    write(cfg, {"dsh_version_pin": "expected"})
    monkeypatch.setattr(snapshot, "ROOT", str(tmp_path))
    for folder, version in ((tmp_path / "runs", "live"), (archive, "archived")):
        (folder / "_setup").mkdir(parents=True)
        write(folder / "_setup" / "setup.json", {"dsh_version": version})
    for expected in ("archived", None):
        if expected is None:
            (archive / "_setup" / "setup.json").unlink()
        assert report(archive)["meta"]["dsh_version"] == expected
        snap = snapshot.export_snapshot(str(archive), "std", str(tmp_path / "snap.json"), str(cfg))
        assert snap["dsh_version"] == expected


def test_v140_external_dependencies_trigger_regrading(office, tmp_path, monkeypatch):
    scripts = tmp_path / "judge"
    scripts.mkdir()
    private = tmp_path / "gold"
    private.mkdir()
    helper, truth = scripts / "helper.py", private / "value"
    helper.write_text("N = 42", encoding="utf8")
    truth.write_text("42", encoding="utf8")
    script = scripts / "grader.py"
    script.write_text(
        "import json, os, pathlib, sys, runpy\n"
        "n=runpy.run_path(str(pathlib.Path(__file__).with_name('helper.py')))['N']\n"
        "gold=int((pathlib.Path(sys.argv[1])/'value').read_text())\n"
        "json.dump({'pass': n == gold and os.getenv('TEST_MODE') == 'allow'},open(sys.argv[2],'w'))\n"
        "print(json.dumps({'pass': True}))\n", encoding="utf8")
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(private))
    monkeypatch.setenv("DSHB_EXTERNAL_ENV_ALLOW", "TEST_MODE")
    monkeypatch.setenv("TEST_MODE", "allow")
    monkeypatch.setenv("DSHB_EXTERNAL_GRADER_VERSION", "1")
    cmd = [sys.executable, str(script), "{private_root}", "{result_file}"]
    att = row("std", "O01", task_sha=external_suite.task_fingerprint(external_suite.load_task_dir(str(office))))
    (tmp_path / "_logs" / att["rid"] / "work").mkdir(parents=True)
    rows(tmp_path / "attempts_std_r0.jsonl", [att])
    def grade_once():
        cli("grade_runs.py", "--tasks", office.parent, "--runs", tmp_path, "--grader-cmd", json.dumps(cmd))
        return read(tmp_path / "results_std_r0.jsonl")
    first = grade_once()
    assert first["pass"] and grade_once() == first
    truth.write_text("41", encoding="utf8")
    second = grade_once()
    assert not second["pass"] and "grader_error" not in second["detail"]
    helper.write_text("N = 41", encoding="utf8")
    third = grade_once()
    assert third["pass"]
    monkeypatch.setenv("TEST_MODE", "deny")
    last = grade_once()
    assert not last["pass"] and len({r["grading_id"] for r in (first, second, third, last)}) == 4


def test_v140_selftest_missing_reference_fails(tmp_path):
    tid = "code-algo-echo-0"
    td = tmp_path / tid
    shutil.copytree(ROOT / "tasks" / tid, td)
    (td / "hidden").mkdir(exist_ok=True)
    for rel, data in answers.hidden_from_pack(ROOT / "tasks", tid).items():
        if not rel.startswith("reference/"):
            f = td / "hidden" / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
    result = cli("selftest.py", tmp_path, tid, expected=1)
    assert "MISSING_ORACLE" in result.stdout and "1 problems" in result.stdout


def test_v140_fetch_refuses_changed_answer(monkeypatch):
    import fetch_data
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import build_public
    record = {"id": 1, "question": "q", "A": "a", "B": "b", "C": "c", "D": "d", "answer": "B"}
    meta = dict(subject="s", row_id=1, task_id="t", dimension="d", source_id="s/val/1", stratum="s",
                role="reserve", grader="mcq", timeout_s=60, task_json_sha256="same", answer_json_sha256="wrong")
    monkeypatch.setattr(fetch_data, "_rows", lambda *a: [record])
    monkeypatch.setattr(fetch_data, "_task_json_hash", lambda *a: "same")
    monkeypatch.setattr(build_public, "write_task", lambda *a, **kw: pytest.fail("wrote unverified data"))
    for check in (True, False):
        assert "答案" in fetch_data.fetch_ceval(dict(source_label="x", license="test"), [meta], check)[0][1]


def test_v140_fetch_pins_revision_and_bytes(monkeypatch, tmp_path):
    import fetch_data
    import hashlib
    monkeypatch.syspath_prepend(str(ROOT / "tools"))
    import build_public
    subject = "math"
    pv = dict(dataset="org/ceval", revision="a" * 40, val_parquet_sha256={subject: "b" * 64})
    urls = []
    monkeypatch.setitem(sys.modules, "duckdb", object())  # never parse bytes with a bad digest
    monkeypatch.setattr(fetch_data, "_download", lambda url: urls.append(url) or b"drift")
    with pytest.raises(SystemExit, match="摘要不符"):
        fetch_data._rows(pv, subject)
    assert urls == [f"https://huggingface.co/datasets/org/ceval/resolve/{pv['revision']}/math/val-00000-of-00001.parquet"]
    meta = dict(prompt="测试", grader="mcq")
    build_public.write_task(tmp_path, "t", meta)
    digest = hashlib.sha256((tmp_path / "t" / "task.json").read_bytes()).hexdigest()
    assert digest == fetch_data._task_json_hash("t", meta)


def test_v140_grading_id_binds_named_file_arguments(tmp_path):
    path = tmp_path / "answers"
    task = dict(grader="external_cmd", grader_cmd=[sys.executable, "--gold=" + str(path), "{result_file}"])
    path.write_bytes(b"v1")
    before = grade._grading_id(task, {})
    path.write_bytes(b"v2")
    assert grade._grading_id(task, {}) != before


def test_v140_external_grading_id_stable_across_shell_env_and_private_root_move(tmp_path, monkeypatch):
    import os
    scripts = tmp_path / "judge"
    scripts.mkdir()
    script = scripts / "grader.py"
    script.write_text("print('ok')\n", encoding="utf-8")
    priv_a = tmp_path / "priv_a"
    priv_b = tmp_path / "priv_b"
    for d in (priv_a, priv_b):
        d.mkdir()
        (d / "truth.txt").write_text("42", encoding="utf-8")
    task = dict(task_id="O01", grader="external_cmd",
                grader_cmd=["{python}", str(script), "{private_root}", "{result_file}"])
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(priv_a))
    monkeypatch.setenv("DSHB_EXTERNAL_ENV_ALLOW", "TOLERANCE")
    monkeypatch.setenv("TOLERANCE", "0.01")
    monkeypatch.setenv("TEMP", str(tmp_path / "t1"))
    monkeypatch.setenv("TMP", str(tmp_path / "t1"))
    monkeypatch.setenv("HOME", str(tmp_path / "h1"))
    gid1 = grade._grading_id(task, {})
    # Varying OS/shell boilerplate env vars and relocating identical private data must preserve grading_id.
    monkeypatch.setenv("TEMP", str(tmp_path / "t2"))
    monkeypatch.setenv("TMP", str(tmp_path / "t2"))
    monkeypatch.setenv("HOME", str(tmp_path / "h2"))
    monkeypatch.setenv("PATH", str(tmp_path / "bin") + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(priv_b))
    gid2 = grade._grading_id(task, {})
    assert gid1 == gid2
    # Two arms graded in different shells/temp dirs remain pairable in analyze.compatible_items.
    arm_a = {("O01", "sha1", 0): {"grading_id": gid1}}
    arm_b = {("O01", "sha1", 0): {"grading_id": gid2}}
    assert analyze.compatible_items(arm_a, arm_b) == {("O01", "sha1")}
    # Semantic allowlisted variable change still invalidates grading_id.
    monkeypatch.setenv("TOLERANCE", "0.02")
    assert grade._grading_id(task, {}) != gid1
    # Standard interpreter at argv[0] or under wrappers normalizes portably.
    task_py = dict(task, grader_cmd=["python", str(script), "{private_root}", "{result_file}"])
    task_sys = dict(task, grader_cmd=[sys.executable, str(script), "{private_root}", "{result_file}"])
    monkeypatch.setenv("TOLERANCE", "0.01")
    assert grade._grading_id(task_py, {}) == gid1
    assert grade._grading_id(task_sys, {}) == gid1
    # OFFICE_BENCH_PRIVATE vs DSHB_PRIVATE_ROOT vs both pointing to the same dir produce identical grading_id.
    monkeypatch.delenv("DSHB_PRIVATE_ROOT", raising=False)
    monkeypatch.setenv("OFFICE_BENCH_PRIVATE", str(priv_a))
    assert grade._grading_id(task, {}) == gid1
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(priv_a))
    assert grade._grading_id(task, {}) == gid1
    # Script placed inside private_root keeps grading_id identical when private_root moves.
    (priv_a / "judge.py").write_text("print('ok')\n", encoding="utf-8")
    (priv_b / "judge.py").write_text("print('ok')\n", encoding="utf-8")
    monkeypatch.delenv("OFFICE_BENCH_PRIVATE", raising=False)
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(priv_a))
    t_rel_a = dict(task, grader_cmd=[sys.executable, str(priv_a / "judge.py"), "{result_file}"])
    g_rel_a = grade._grading_id(t_rel_a, {})
    monkeypatch.setenv("DSHB_PRIVATE_ROOT", str(priv_b))
    t_rel_b = dict(task, grader_cmd=["{python}", str(priv_b / "judge.py"), "{result_file}"])
    assert grade._grading_id(t_rel_b, {}) == g_rel_a
    # Wrapper commands (env/cmd) and pythonw skip standard interpreter binary without drift.
    inp_wrap = grade._external_inputs(["cmd", "/c", "{python}", str(script), "{result_file}"], task)
    assert not any("{python}" in k for k in inp_wrap["scripts"])
    assert grade._canonical_interpreter("pythonw") == "{python}"
    # Custom binary named 'python' in a private directory is NOT skipped as an interpreter.
    fake_py_dir = tmp_path / "custom_bin"
    fake_py_dir.mkdir()
    fake_py = fake_py_dir / "python"
    fake_py.write_text("#!/bin/sh\necho v1\n", encoding="utf-8")
    assert grade._canonical_interpreter(str(fake_py), str(fake_py)) is None
    t_custom = dict(task, grader_cmd=[str(fake_py), "{result_file}"])
    gc1 = grade._grading_id(t_custom, {})
    fake_py.write_text("#!/bin/sh\necho v2\n", encoding="utf-8")
    assert grade._grading_id(t_custom, {}) != gc1
    # Extensionless wrapper script binds sibling helper in its directory.
    wrap_dir = tmp_path / "wrap_dir"
    wrap_dir.mkdir()
    wrapper = wrap_dir / "run_grader"
    sib = wrap_dir / "helper.dat"
    wrapper.write_text("echo ok\n", encoding="utf-8")
    sib.write_text("v1", encoding="utf-8")
    t_wrap = dict(task, grader_cmd=["bash", str(wrapper), "{result_file}"])
    gw1 = grade._grading_id(t_wrap, {})
    sib.write_text("v2", encoding="utf-8")
    assert grade._grading_id(t_wrap, {}) != gw1
    # Executing a script from candidate-writable {work_dir}/{deliverables} is refused; passing {work_dir} as data arg is allowed.
    for bad_cmd in (["{python}", "{work_dir}/grader.py", "{result_file}"],
                    ["{deliverables}/eval.sh", "{result_file}"]):
        with pytest.raises(ValueError, match="被测工作区"):
            grade._external_inputs(bad_cmd, task)
        res_bad = grade.g_external_cmd(dict(task, grader_cmd=bad_cmd), str(tmp_path), str(tmp_path))
        assert res_bad["pass"] is False and "被测工作区" in res_bad["detail"].get("grader_error", "")
    assert grade._external_inputs(["{python}", str(script), "{work_dir}", "{result_file}"], task)["scripts"]


def test_v140_check_tasks_verifies_local_fetched_answer_hash(tmp_path):
    import hashlib
    root = tmp_path / "repo"
    (root / "manifest").mkdir(parents=True)
    # Minimal regular task so check_tasks runs cleanly alongside the fetched upstream task.
    t1 = root / "tasks" / "regular-1"
    (t1 / "workspace").mkdir(parents=True)
    (t1 / "hidden").mkdir(parents=True)
    t1_meta = {"task_id": "regular-1", "dimension": "知识", "source": "self", "source_id": "self-1",
               "license": "MIT", "role": "main", "grader": "exact_int", "prompt": "1+1", "timeout_s": 60}
    (t1 / "task.json").write_text(json.dumps(t1_meta), encoding="utf-8")
    (t1 / "hidden" / "answer.json").write_text('{"answer": 2}', encoding="utf-8")
    (root / "manifest" / "manifest.csv").write_text(
        "task_id,dimension,source,source_id,license,role,grader,timeout_s\n"
        "regular-1,知识,self,self-1,MIT,main,exact_int,60\n",
        encoding="utf-8",
    )
    (root / "manifest" / "manifest.jsonl").write_text(json.dumps(t1_meta) + "\n", encoding="utf-8")
    # Local fetched C-Eval task
    ce = root / "tasks" / "know-ceval-demo"
    (ce / "workspace").mkdir(parents=True)
    (ce / "hidden").mkdir(parents=True)
    ce_task_bytes = json.dumps({"task_id": "know-ceval-demo", "grader": "mcq", "prompt": "q"}).encode("utf-8")
    ce_ans_bytes = b'{"answer": "A"}'
    (ce / "task.json").write_bytes(ce_task_bytes)
    (ce / "hidden" / "answer.json").write_bytes(ce_ans_bytes)
    upstream = {
        "providers": {"ceval": {"dataset": "ceval/ceval-exam", "revision": "a" * 40}},
        "tasks": [{
            "task_id": "know-ceval-demo", "provider": "ceval",
            "task_json_sha256": hashlib.sha256(ce_task_bytes).hexdigest(),
            "answer_json_sha256": hashlib.sha256(ce_ans_bytes).hexdigest(),
        }],
    }
    (root / "manifest" / "upstream.json").write_text(json.dumps(upstream), encoding="utf-8")
    answers.pack(str(root / "tasks"))  # pack both regular-1 and know-ceval-demo into _answers.bin
    p_ok = cli("check_tasks.py", "--root", root)
    assert "三方一致" in p_ok.stdout
    # DSHB_ANSWERS pointing elsewhere must NOT mask or break local tasks/_answers.bin verification.
    env_override = dict(__import__("os").environ, DSHB_ANSWERS=str(tmp_path / "nonexistent.bin"))
    p_env = subprocess.run([sys.executable, str(BENCH / "check_tasks.py"), "--root", str(root)],
                           capture_output=True, encoding="utf-8", errors="replace", env=env_override)
    assert p_env.returncode == 0 and "已忽略 DSHB_ANSWERS" in p_env.stdout
    # Tamper plain hidden/answer.json
    (ce / "hidden").mkdir(exist_ok=True)
    (ce / "hidden" / "answer.json").write_bytes(b'{"answer": "B"}')
    p_bad_plain = cli("check_tasks.py", "--root", root, expected=1)
    assert "hidden/answer.json 哈希" in p_bad_plain.stdout
    # Repack tampered answer into _answers.bin (plain hidden/ removed by pack)
    answers.pack(str(root / "tasks"))
    assert not (ce / "hidden").exists()
    p_bad_pack = cli("check_tasks.py", "--root", root, expected=1)
    assert "答案桶内" in p_bad_pack.stdout and "answer.json" in p_bad_pack.stdout
    # Missing answer_json_sha256 in upstream.json is rejected rather than silently skipped.
    bad_up = json.loads(json.dumps(upstream))
    del bad_up["tasks"][0]["answer_json_sha256"]
    (root / "manifest" / "upstream.json").write_text(json.dumps(bad_up), encoding="utf-8")
    p_no_hash = cli("check_tasks.py", "--root", root, expected=1)
    assert "缺少必填字段 answer_json_sha256" in p_no_hash.stdout
