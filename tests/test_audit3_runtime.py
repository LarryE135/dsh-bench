"""离线复现第三轮运行审计。进程和网络均由内存替身提供。"""
from collections import Counter
import gzip
import http.client
import io
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bench"))
import analyze, events, outcomes, request_quality, run_bench, usage_proxy  # noqa: E402


@pytest.mark.parametrize("rc", [-9, -15, -11, 1, 0])
@pytest.mark.parametrize("reason", ["external", "stop", "cleanup"])
def test_b07_interrupt_requires_runner_evidence(monkeypatch, reason, rc):
    proc = Mock(pid=15362001)
    proc.wait.return_value = rc
    monkeypatch.setattr(run_bench, "_spawn", lambda *args: proc)
    monkeypatch.setattr(run_bench, "_finish_tree", lambda p: None)
    stop = threading.Event()
    if reason == "stop":
        stop.set()
    elif reason == "cleanup":
        run_bench.kill_tree(proc, interrupted=True)
    status = run_bench.run_proc([], None, None, 2, None, None, stop=stop)
    assert status == ("interrupted" if reason != "external" else f"exit{rc}" if rc else "ok")
    assert proc not in run_bench.ACTIVE and proc.pid not in run_bench.INTERRUPTED


def _slot(tmp_path, monkeypatch, invoke, **extra):
    task = tmp_path / "tasks" / "T"
    (task / "workspace").mkdir(parents=True)
    spec = dict(task_id="T", grader="exact_int", dimension="unit", source="test", prompt="1+1", timeout_s=30)
    (task / "task.json").write_text(json.dumps({**spec, **extra}), encoding="utf-8")
    cfg = dict(seed=1, model="m", grading="manual", dsh_command=["mock"], arms={"std": {"profile": "p"}},
               dsh_home=str(tmp_path / "home"), work_root=str(tmp_path / "work"), state_root=str(tmp_path / "state"),
               _experiment={"id": "exp", "model": "m"})
    monkeypatch.setattr(run_bench, "tag", lambda *args: None)
    monkeypatch.setattr(run_bench, "GATE", None)
    monkeypatch.setattr(run_bench.isolation, "clean_env", lambda *args: {})
    monkeypatch.setattr(run_bench, "run_proc", invoke)
    out = tmp_path / "runs"
    assert run_bench.run_slot(cfg, "std", [0], "main", str(task.parent), str(out), 8701) == 1
    return json.loads(next(out.glob("attempts_*.jsonl")).read_bytes())


@pytest.mark.parametrize("error,submitted", [(run_bench.LaunchError, False), (OSError, True)])
def test_b06_slot_records_dispatch_state(tmp_path, monkeypatch, error, submitted):
    def fail(*args, **kwargs):
        raise error("simulated failure")

    row = _slot(tmp_path, monkeypatch, fail)
    assert row["submitted"] is submitted
    assert row["status"] == ("archive_error" if submitted else "crash")
    assert outcomes.no_answer(row) is (not submitted)


def test_b06_forgotten_crashes_require_explicit_false(tmp_path):
    base = dict(arm="std", experiment={"id": "exp"}, task_id="T", task_sha="sha", status="crash")
    rows = [dict(base, rid=str(i), rep=i, **details) for i, details in enumerate(
        [{}, {"submitted": True}, {"submitted": None}, {"submitted": 0}, {"submitted": False}])]
    (tmp_path / "_forgotten.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows * 2), encoding="utf-8")
    assert run_bench.forgotten_counts(tmp_path, "std", "exp", {"T": "sha"}) == {("T", i): 1 for i in range(4)}


@pytest.mark.parametrize("offset", [0, 10])
def test_br08_handoff_counts_prunes_per_process(tmp_path, monkeypatch, offset):
    parts = []

    def invoke(cmd, cwd, env, timeout, stdout, stderr, **kwargs):
        turn = len(parts) + 1
        seq = 1 if turn == 1 else 1 + offset
        prune = dict(type="compaction/prune", seq=seq + 2, shadowedSeqs=[seq + 1], shadowedTokens=100 * turn)
        rows = [dict(type="tool/call", name="read", callId="same", seq=seq, args={"path": "data.csv"}),
                dict(type="tool/result", name="read", callId="same", seq=seq + 1, durationMs=10 * turn),
                prune, prune, dict(type="final", usage={"totalTokens": 30 * turn})]
        parts.append(events.analyze_events(rows))
        Path(stdout).write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
        Path(stderr).write_bytes(b"")
        name = "draft.json" if turn == 1 else "result.json"
        (Path(cwd) / name).write_text(json.dumps({"turn": turn}), encoding="utf-8")
        return "ok"

    row = _slot(tmp_path, monkeypatch, invoke, grader="self_json_strict", revision_prompt="Revise the result.")
    assert row["status"] == "ok" and len(row["handoff"]["phases"]) == 2
    summary = row["events"]
    expected = events.merge_summaries(parts)
    assert {k: summary[k] for k in expected} == expected
    assert (summary["pruned_count"], summary["pruned_tokens"], summary["ev_total"]) == (2, 300, 90)
    assert summary["tool_stats"]["read"]["pruned"] == 2
    log = tmp_path / "runs" / "_logs" / row["rid"]
    (log / "events.jsonl.revision").unlink()
    assert events.analyze_events(events.iter_jsonl(log / "events.jsonl")) == expected
    assert events.summarize_run(log / "events.jsonl") == summary
    assert json.loads((log / "work" / "delivery.json").read_bytes()) == {"draft": {"turn": 1}, "revision": {"turn": 2}}


def _forward(monkeypatch, data, *, compressed=False, step=13, short=False):
    wire = gzip.compress(data) if compressed else data
    chunks = [wire[i:i + step] for i in range(0, len(wire), step)]
    parts = iter(chunks)
    reply = SimpleNamespace(status=200, length=int(short), read1=lambda n: next(parts, b""),
                            getheaders=lambda: [("Content-Type", "text/event-stream")],
                            getheader=lambda k: "gzip" if compressed and k == "Content-Encoding" else None)
    conn = Mock()
    conn.getresponse.return_value = reply
    monkeypatch.setattr(http.client, "HTTPConnection", lambda *args, **kwargs: conn)
    records = []
    h = SimpleNamespace(server=SimpleNamespace(tag="r", upstream="http://offline.invalid", dropped=0),
                        path="/v1/messages", headers={"Content-Length": "2"}, rfile=io.BytesIO(b"{}"),
                        wfile=io.BytesIO(), send_response=Mock(), send_header=Mock(), end_headers=Mock(),
                        _account=records.append)
    h._relay = lambda response: usage_proxy.H._relay(h, response)
    usage_proxy.H._forward(h, "POST")
    sent = b"".join(b"%x\r\n%s\r\n" % (len(part), part) for part in chunks)
    assert h.wfile.getvalue() == sent + (b"" if short else b"0\r\n\r\n")
    record, = records
    return record


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("compressed", [False, True])
@pytest.mark.parametrize("step", [1, 13])
def test_br06_multiline_sse_across_chunks(monkeypatch, newline, compressed, step):
    payload = {"model": "模型", "choices": [], "usage": {
        "prompt_tokens": 101, "completion_tokens": 13, "prompt_tokens_details": {"cached_tokens": 80},
        "completion_tokens_details": {"reasoning_tokens": 6}}}
    fields = ["data: " + s for s in json.dumps(payload, ensure_ascii=False, indent=2).splitlines()]
    fields.insert(2, ": keep-alive")
    wire = newline.join(["\ufeff: hello", "retry: 1000", "id: 4", "event: message", *fields, "", "data: [DONE]", "", ""])
    r = _forward(monkeypatch, wire.encode(), compressed=compressed, step=step)
    assert (r["resp_model"], r["prompt_tokens"], r["completion_tokens"], r["reasoning_tokens"]) == ("模型", 101, 13, 6)
    assert (r["prompt_cache_hit_tokens"], r["derived"]["prompt_cache_miss_tokens"]) == (80, 21)
    assert "usage_decode_error" not in r and "incomplete" not in r


def test_br06_json_controls_missing_usage_and_decode_failures(monkeypatch):
    plain = b'{\n  "model":"m","choices":[],\n  "usage":{"prompt_tokens":3,"completion_tokens":0}\n}'
    assert usage_proxy.response_usage([gzip.compress(plain)], "gzip")["prompt_tokens"] == 3
    for data in (b": keep-alive\n\nid: 2\nretry: 500\n\n", b"data: [DONE]\n\n",
                 b'data: {"model":"m","choices":[]}\n\n'):
        assert "usage_decode_error" not in usage_proxy.response_usage([data], "")
    bad = _forward(monkeypatch, b'data: {"bad"\n\ndata: {"model":"m","choices":[]}\n\n')
    assert bad["usage_decode_error"] == "invalid SSE data" and bad["resp_model"] == "m"
    assert usage_proxy.response_usage([b'{"bad":'], "")["usage_decode_error"] == "invalid JSON body"
    assert usage_proxy.response_usage([gzip.compress(plain)[:-1]], "gzip")["usage_decode_error"] == "incomplete gzip response"
    monkeypatch.setattr(usage_proxy, "MAX_USAGE_BODY", 64)
    assert "usage_decode_error" in usage_proxy.response_usage([b"data: " + b"x" * 65 + b"\n\n"], "")
    assert "usage_decode_error" in usage_proxy.response_usage([b"data: 123456789\n" * 8 + b"\n"], "")


START = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"m",'
         b'"usage":{"input_tokens":100,"output_tokens":1}}}\n\n')
DELTA = b'data: {"type":"message_delta","usage":{"output_tokens":20}}\n\n'
STOP = b'event: message_stop\ndata: {"type":"message_stop"}\n\n'


@pytest.mark.parametrize("suffix,error,stopped,short", [
    (DELTA + STOP, False, True, False),
    (b'event: error\ndata: {"error":{"type":"overloaded_error"}}\n\n', True, False, False),
    (b'event: error\ndata: {}\n\n' + STOP, True, True, False),
    (b'data: {"type":"error"}\n\n', True, False, False),
    (b"", False, False, False),
    (DELTA + b"data: [DONE]\n\n", False, False, False),
    (b"", False, False, True),
])
def test_bn05_messages_keeps_usage_but_requires_clean_stop(monkeypatch, tmp_path, suffix, error, stopped, short):
    r = _forward(monkeypatch, START + suffix, short=short)
    complete = stopped and not error
    assert r["status"] == 200 and r["message_stop"] is stopped and r.get("stream_error", False) is error
    assert r["input_tokens"] == 100 and r["output_tokens"] == (20 if DELTA in suffix else 1)
    assert ("upstream_error" in r) is short
    statuses = Counter(request_quality.response_status(u) for u in [r] * 2 + [{"status": 200}] * 64)
    total, failed = request_quality.status_counts(statuses)
    assert (total, failed) == (66, 0 if complete else 2)
    assert request_quality.rate_ok(total, failed) is complete
    sample = {"task_id": "T", "arm": "std", "rid": "r", "rep": 0, "status": "ok", "pass": True}
    (tmp_path / "results_std.jsonl").write_text(json.dumps(sample) + "\n", encoding="utf-8")
    (tmp_path / "usage_std.jsonl").write_text(json.dumps(r) + "\n", encoding="utf-8")
    measured = analyze.load(tmp_path, analyze.PRICE_DEFAULT)["std"][("T", 0)]
    assert measured["usage_missing"] is (not complete)
    assert measured["usage"]["out"] == r["output_tokens"]
