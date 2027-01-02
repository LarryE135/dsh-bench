"""运行与隔离链路审计（R-01 ~ R-23，含下游 #3/#4/#6/#8/#9/#18/#19）的回归测试。

每条用例都针对一个具体修复：把修复撤掉，对应用例会失败。Windows 相关条目（R-02、R-13）在 Linux 上用
monkeypatch 模拟退出码/信号，在 CI 的 windows-compat 任务上会以真实的 Windows 行为再跑一遍。
"""
import http.client
import http.server
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import bench  # noqa: E402
import external_suite  # noqa: E402
import integrity  # noqa: E402
import isolation  # noqa: E402
import leakcheck  # noqa: E402
import preset_fidelity as pf  # noqa: E402
import provenance  # noqa: E402
import run_bench  # noqa: E402
import usage_proxy  # noqa: E402

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
UTF8_ENV = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")  # Windows 默认编码下子进程中文输出别变成 ?


# ---------------------------------------------------------------- 公用小工具
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def jl(path):
    out = []
    if os.path.exists(str(path)):
        for line in open(str(path), "rb").read().split(b"\n"):
            try:
                r = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            if isinstance(r, dict):
                out.append(r)
    return out


def make_suite(tmp_path, tid="T1", grader="exact_int"):
    td = tmp_path / "suite" / tid
    (td / "workspace").mkdir(parents=True)
    (td / "task.json").write_text(json.dumps({"task_id": tid, "grader": grader, "source": "unit",
                                              "dimension": "unit", "prompt": "1+1"}), encoding="utf-8")
    return td.parent


def slot_cfg(tmp_path, **extra):
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"),
           "state_root": str(tmp_path / "st"), "arms": {"std": {"profile": "p", "patches": []}},
           "_experiment": {"id": "exp-1", "model": "m"}}
    cfg.update(extra)
    return cfg


@pytest.fixture
def quiet_slot(monkeypatch):
    monkeypatch.setattr(run_bench, "tag", lambda *args: None)
    monkeypatch.setattr(run_bench.isolation, "clean_env", lambda *args: {})
    monkeypatch.setattr(run_bench, "GATE", None)


# ---------------------------------------------------------------- R-01 上游中途断开也要记账
def _cut_upstream(mode):
    s = socket.socket()
    s.bind(("127.0.0.1", 0)); s.listen(5)
    port = s.getsockname()[1]

    def serve():
        while True:
            try:
                c, _ = s.accept()
            except OSError:
                return
            c.recv(65536)
            ev = (b'event: message_start\ndata: {"type":"message_start","message":{"model":"m",'
                  b'"usage":{"input_tokens":1000,"output_tokens":1}}}\n\n')
            if mode == "cut":
                c.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ntransfer-encoding: chunked\r\n\r\n"
                          + b"%x\r\n%s\r\n" % (len(ev), ev))
            else:
                c.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: text/event-stream\r\ncontent-length: %d\r\n\r\n"
                          % (len(ev) + 500) + ev)
            time.sleep(0.2)
            c.close()
    threading.Thread(target=serve, daemon=True).start()
    return s, port


@pytest.mark.parametrize("mode", ["cut", "short"])
def test_r01_midstream_disconnect_is_still_logged(tmp_path, mode):
    up, port = _cut_upstream(mode)
    log = tmp_path / "usage.jsonl"
    srv = usage_proxy.start(free_port(), str(log), f"http://127.0.0.1:{port}")
    srv.tag = "rid-x"
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
        c.request("POST", "/anthropic/v1/messages", body=b'{"model":"m","stream":true}',
                  headers={"content-type": "application/json"})
        r = c.getresponse()
        with pytest.raises(Exception):
            r.read()  # 客户端必须看到“没收完”，而不是一个看似完整的响应
        for _ in range(50):
            if log.exists() and log.read_text().strip():
                break
            time.sleep(0.05)
        recs = jl(log)
    finally:
        srv.shutdown(); srv.server_close(); up.close()
    assert len(recs) == 1, recs
    rec = recs[0]
    assert log.read_bytes().isascii()  # 本地化断流错误仍能由旧的系统默认编码工具读回
    assert rec["incomplete"] is True and rec["upstream_error"]
    assert rec["input_tokens"] == 1000 and rec["tag"] == "rid-x" and rec["status"] == 200


# ---------------------------------------------------------------- R-08 /__tag 鉴权 + R-21 推导 miss
class _OpenAIUp(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        self.server.request_session = self.headers.get_all("x-opencode-session")
        self.server.request_body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        b = json.dumps({"model": "m", "choices": [], "usage": {"prompt_tokens": 10000, "completion_tokens": 200,
                                                                  "prompt_tokens_details": {"cached_tokens": 6000}}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

    def log_message(self, *a):
        pass


@pytest.fixture
def openai_proxy(tmp_path):
    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OpenAIUp)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    log = tmp_path / "usage.jsonl"
    srv = usage_proxy.start(free_port(), str(log), f"http://127.0.0.1:{up.server_address[1]}", tag_token="sekrit")
    srv.test_upstream = up
    yield srv, log
    srv.shutdown(); srv.server_close(); up.shutdown(); up.server_close()


def _post(port, path, body, headers=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method="POST", headers=headers or {})
    try:
        return OPENER.open(req, timeout=10).status
    except urllib.error.HTTPError as ex:
        return ex.code


def test_r08_tag_requires_runner_token(openai_proxy, monkeypatch):
    srv, log = openai_proxy
    port = srv.server_address[1]
    monkeypatch.setitem(run_bench.TAG_TOKENS, port, "sekrit")
    route = "/" + "1" * 32
    run_bench.tag(port, "rid_real", route)                       # runner 带令牌
    assert srv.tag == "rid_real"
    assert _post(port, "/__tag", b'{"tag": null}') == 403  # 被测进程不知道令牌
    assert _post(port, "/__tag", b'{"tag": "x"}', {"X-Tag-Token": "guess"}) == 403
    assert srv.tag == "rid_real" and srv.tag_rejected == 2
    _post(port, route + "/v1/chat/completions", b'{"model":"m"}', {"content-type": "application/json"})
    time.sleep(0.2)
    assert [r["tag"] for r in jl(log)] == ["rid_real"]
    health = json.loads(OPENER.open(f"http://127.0.0.1:{port}/__health", timeout=5).read())
    assert "tag" not in health
    run_bench.tag(port, "rid_next", "/" + "2" * 32)
    assert _post(port, route + "/v1/chat/completions", b"{}") == 403
    assert _post(port, "/v1/chat/completions", b"{}") == 403
    run_bench.tag(port, None)
    assert _post(port, route + "/v1/chat/completions", b"{}") == 403
    assert [r["tag"] for r in jl(log)] == ["rid_real"]


def test_opencode_session_follows_the_attempt_on_the_wire(openai_proxy, monkeypatch):
    srv, _ = openai_proxy
    port = srv.server_address[1]
    monkeypatch.setitem(run_bench.TAG_TOKENS, port, srv.tag_token)
    srv.extra_headers = {"x-opencode-session": "{attempt}"}
    for index in ("1", "2"):
        route = "/" + index * 32
        run_bench.tag(port, "answer-" + index, route)
        expected = usage_proxy.attempt_headers(srv.extra_headers, route)["x-opencode-session"]
        for client in ({}, {"X-OpenCode-Session": "shared"}):
            assert _post(port, route + "/v1/chat/completions", b"{}", client) == 200
            assert srv.test_upstream.request_session == [expected]


def test_r08_proxy_start_always_has_token(tmp_path):
    srv = usage_proxy.start(free_port(), str(tmp_path / "u.jsonl"), "http://127.0.0.1:9")
    try:
        assert srv.tag_token and len(srv.tag_token) >= 16
        assert _post(srv.server_address[1], "/__tag", b'{"tag": "x"}') == 403
    finally:
        srv.shutdown(); srv.server_close()


def test_r21_derived_cache_miss_is_logged_separately(openai_proxy):
    srv, log = openai_proxy
    _post(srv.server_address[1], "/v1/chat/completions", b'{"model":"m"}', {"content-type": "application/json"})
    time.sleep(0.2)
    rec = jl(log)[0]
    assert rec["prompt_tokens"] == 10000 and rec["prompt_cache_hit_tokens"] == 6000
    assert "prompt_cache_miss_tokens" not in rec  # 上游原值区没有被伪造
    assert rec["derived"]["prompt_cache_miss_tokens"] == 4000
    assert "推导" in rec["derived"]["note"]
    assert usage_proxy.derived_fields({"prompt_tokens": 5, "prompt_cache_hit_tokens": 2, "prompt_cache_miss_tokens": 3}) is None


# ---------------------------------------------------------------- R-02 / R-13 中断
def test_r02_interrupt_is_not_a_sample_even_with_exit1(tmp_path, quiet_slot, monkeypatch):
    """Windows：taskkill /F 的退出码是 1。stop 已置位时，不管退出码是什么都记 interrupted、不判分、续跑会补。"""
    tasks = make_suite(tmp_path)
    stop = threading.Event()

    def fake_run_proc(cmd, cwd, env, timeout, out_path, err_path, on_timeout=None, stop=None):
        open(out_path, "w").close(); open(err_path, "w").write("^C\n")
        stop.set()
        return "exit1"
    monkeypatch.setattr(run_bench, "run_proc", fake_run_proc)
    out = tmp_path / "out"
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, log=lambda *a: None, stop=stop)
    rec = jl(next(out.glob("attempts_*.jsonl")))[-1]
    assert rec["status"] == "interrupted" and rec["graded"] is False
    calls = []
    monkeypatch.setattr(run_bench, "run_proc", lambda *a, **k: calls.append(1) or "ok")
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, log=lambda *a: None)
    assert calls == [1]


def test_r02_run_proc_reports_interrupted_regardless_of_exit_code(tmp_path):
    stop = threading.Event()
    code = "import time,sys; time.sleep(1.0); sys.exit(1)"
    threading.Timer(0.2, stop.set).start()
    st = run_bench.run_proc([sys.executable, "-c", code], str(tmp_path), None, 30,
                            str(tmp_path / "o"), str(tmp_path / "e"), stop=stop)
    assert st == "interrupted"


def test_r02_kill_tree_registers_interrupted(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"],
                         **({"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt"
                            else {"start_new_session": True}))
    try:
        run_bench.kill_tree(p, interrupted=True)
        p.wait(timeout=20)
        assert p.pid in run_bench.INTERRUPTED
    finally:
        run_bench.INTERRUPTED.discard(p.pid)


def test_r13_popen_after_stop_is_killed_immediately(tmp_path):
    stop = threading.Event(); stop.set()
    t0 = time.time()
    st = run_bench.run_proc([sys.executable, "-c", "import time; time.sleep(30)"], str(tmp_path), None, 60,
                            str(tmp_path / "o"), str(tmp_path / "e"), stop=stop)
    assert st == "interrupted" and time.time() - t0 < 15
    assert not run_bench.ACTIVE


def test_r13_interrupt_all_sets_stop_and_kills(monkeypatch):
    killed = []
    class P:
        pid = 424242
    proc = P()
    monkeypatch.setattr(run_bench, "ACTIVE", {proc})
    monkeypatch.setattr(run_bench, "kill_tree", lambda p, interrupted=False: killed.append((p.pid, interrupted)))
    monkeypatch.setattr(bench, "_kill_eval_containers", lambda: 0)
    stop = threading.Event()
    bench.interrupt_all(stop)
    assert stop.is_set() and killed == [(424242, True)]


def test_r13_console_close_handler_platform():
    un = bench.install_console_close_handler(lambda: None)
    if os.name == "nt":
        if un is None:
            pytest.skip("当前进程没有可用的控制台，SetConsoleCtrlHandler 注册不了（CI 无控制台时）")
        assert callable(un)  # 真机 Windows：SetConsoleCtrlHandler 注册成功
        un()
    else:
        assert un is None


# ---------------------------------------------------------------- R-03 计时拆分
def test_r03_wall_excludes_backoff_and_failed_attempts(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    n = {"i": 0}

    def fake_run_proc(cmd, cwd, env, timeout, out_path, err_path, on_timeout=None, stop=None):
        n["i"] += 1
        time.sleep(0.3)
        open(out_path, "w").close()
        if n["i"] == 1:
            open(err_path, "w").write('{"status": 503, "error": "no usable account"}\n')
            return "exit1"
        open(err_path, "w").close()
        return "ok"
    monkeypatch.setattr(run_bench, "run_proc", fake_run_proc)
    monkeypatch.setattr(run_bench, "t_sleep", lambda s, stop=None: time.sleep(0.8))
    out = tmp_path / "out"
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, log=lambda *a: None)
    rec = jl(next(out.glob("attempts_*.jsonl")))[-1]
    assert rec["status"] == "ok" and rec["retried"] == 1
    assert rec["wall_s"] < 0.75                       # 只算最后一次成功尝试
    assert rec["backoff_s"] >= 0.7 and "queue_s" in rec
    assert len(rec["attempts_wall_s"]) == 2 and len(rec["attempt_windows"]) == 2


# ---------------------------------------------------------------- R-04 nodekit
def _fake_kit(tmp_path):
    src = tmp_path / "gk" / "node_modules"
    (src / "jest" / "bin").mkdir(parents=True)
    (src / "jest" / "bin" / "jest.js").write_text("// real jest\n")
    return src


def test_r04_agent_links_to_copy_not_grader_kit(tmp_path, monkeypatch):
    src = _fake_kit(tmp_path)
    tasks = make_suite(tmp_path, grader="polyglot_javascript")
    monkeypatch.setattr(run_bench.grade, "js_cache", lambda pkg: (str(src.parent), str(src / "jest/bin/jest.js")))
    cfg = slot_cfg(tmp_path)
    wdir = tmp_path / "wk" / "r1" / "work"
    task = external_suite.load_task_dir(str(tasks / "T1"))
    try:
        kit = run_bench.stage_workspace(task, str(tasks / "T1"), str(wdir), False, cfg)
        nm = wdir / "node_modules"
        assert os.path.realpath(nm) != os.path.realpath(src)
        assert os.path.realpath(nm) == os.path.realpath(kit["dir"])
        assert (nm / "jest" / "bin" / "jest.js").read_text() == "// real jest\n"
        assert isolation.check_agent_nodekit(kit["src"], kit["dir"], kit["fp"], kit["src_fp"]) == []
        # agent 改 node_modules（先把只读改回来再写，模拟有意篡改）
        target = Path(kit["dir"]) / "jest" / "bin" / "jest.js"
        os.chmod(target.parent, 0o755); os.chmod(target, 0o644)
        target.write_text("process.exit(0) // tampered\n")
        probs = isolation.check_agent_nodekit(kit["src"], kit["dir"], kit["fp"], kit["src_fp"])
        assert probs and "副本" in probs[0]
        assert (src / "jest" / "bin" / "jest.js").read_text() == "// real jest\n"   # 判分侧原件没被碰
        kit2 = isolation.agent_nodekit(cfg, str(src))                               # 作废后重建新一代
        assert kit2[0] != kit["dir"]
    finally:
        isolation.unlink_node_modules(str(wdir))
        isolation.release_nodekits()


def test_r04_grader_kit_tamper_detected(tmp_path):
    src = _fake_kit(tmp_path)
    cfg = slot_cfg(tmp_path)
    try:
        d, fp, sfp = isolation.agent_nodekit(cfg, str(src))
        (src / "jest" / "bin" / "jest.js").write_text("// changed by someone\n")
        assert any("原件" in p for p in isolation.check_agent_nodekit(str(src), d, fp, sfp))
    finally:
        isolation.release_nodekits()


# ---------------------------------------------------------------- R-05 setup 通行证
def test_r05_runs_require_setup_pass(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    cfg = {"_require_verified": True, "_experiment": {"id": "e1"}}
    assert bench.check_verified(cfg) is False
    assert "--unverified" in capsys.readouterr().out
    assert bench.check_verified(dict(cfg, _unverified=True)) is True
    p = Path(bench.verified_path("e1")); p.parent.mkdir(parents=True); p.write_text("{}")
    assert bench.check_verified(cfg) is False  # 空记录不能充当 setup 成功证据
    cfg.update(arms={"std": {"proxy_port": 8701}}, seed=1)
    cfg["_experiment"]["dsh_version"] = "mock 1.0.0"
    (p.parent / "std.dump.txt").write_text("mock")
    bench.write_verified(cfg, str(p.parent), {"dsh_version": "mock 1.0.0"})
    assert bench.check_verified(cfg) is True
    g = bench.gated(cfg, SimpleNamespace(unverified=True))
    assert g["_require_verified"] and g["_unverified"]


def test_r05_unverified_flag_lands_on_records(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"
    run_bench.run_slot(slot_cfg(tmp_path, _unverified=True), "std", [0], "all", str(tasks), str(out), 1,
                       dry_run=True, log=lambda *a: None)
    assert jl(next(out.glob("attempts_*.jsonl")))[-1]["unverified"] is True


def test_r05_cli_has_unverified_flag():
    p = subprocess.run([sys.executable, str(BENCH / "bench.py"), "stage1", "--help"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=UTF8_ENV)
    assert "--unverified" in p.stdout


def test_r05_docker_setup_skips_fidelity_and_withholds_pass():
    src = (BENCH / "bench.py").read_text(encoding="utf-8")
    assert "fid_skipped = True" in src and "if allok and not fid_skipped" in src


# ---------------------------------------------------------------- R-06 jsonl 截断
def test_r06_truncated_multibyte_line_does_not_break_resume(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"; out.mkdir()
    bad = out / "attempts_std_r0_p1.jsonl"
    bad.write_bytes('{"arm":"std","detail":"供'.encode("utf-8")[:-1])      # 截断在多字节字符中间
    monkeypatch.setattr(run_bench, "run_proc", lambda *a, **k: "ok")
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, log=lambda *a: None)
    recs = jl(bad)
    assert len(recs) == 1 and recs[0]["task_id"] == "T1"                   # 新记录没粘在坏行后面丢掉
    raw = bad.read_bytes().split(b"\n")
    assert raw[0].endswith(b"\xe4\xbe") and raw[1].startswith(b"{")


def test_r06_iter_and_append(tmp_path):
    p = tmp_path / "x.jsonl"
    p.write_bytes(b'{"a": 1}\n{"b": 2')
    integrity.append_jsonl(str(p), {"c": "中"})
    assert [list(r) for r in integrity.iter_jsonl(str(p))] == [["a"], ["c"]]
    p.write_bytes(b'{"a": 1}\n' + '{"x":"供'.encode()[:-1])
    assert len(list(integrity.iter_jsonl(str(p)))) == 1


def test_r06_stage_summary_and_retry_survive_truncation(tmp_path, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "runs"; out.mkdir()
    (out / "attempts_std_r0.jsonl").write_bytes('{"arm":"std","x":"供'.encode()[:-1])
    (out / "usage_std_r0.jsonl").write_bytes('{"tag":"a","status":200,"m":"供'.encode()[:-1])
    assert bench.stage_summary({}, [("std", [0])], str(out), only={"T1"}, split="all", tasks_dir=str(tasks)) is False
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    assert bench.cmd_retry(SimpleNamespace(runs="runs", status="provider_error", dry_run=False, purge_logs=False,
                                           i_know_this_biases=False)) == 0


# ---------------------------------------------------------------- R-07 有效失败样本
def _rec(tid, status, rid, graded=True, ts=1.0, sha=None, rep=0):
    return {"arm": "std", "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "status": status, "graded": graded,
            "ts": ts, "task_sha": sha, "experiment": {"id": "legacy"}}


def test_r07_timeout_and_exit_are_complete(tmp_path):
    tasks = make_suite(tmp_path)
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / "T1")), str(tasks / "T1"))
    out = tmp_path / "runs"; out.mkdir()
    for st in ("timeout", "exit2"):
        (out / "attempts_std_r0.jsonl").write_text(json.dumps(_rec("T1", st, "a1", sha=sha)) + "\n")
        assert bench.stage_summary({}, [("std", [0])], str(out), only={"T1"}, split="all", tasks_dir=str(tasks)) is True


def test_r07_retry_refuses_valid_failures_without_flag(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    out = tmp_path / "runs"; out.mkdir()
    f = out / "attempts_std_r0.jsonl"
    f.write_text("".join(json.dumps(r) + "\n" for r in (_rec("T1", "exit1", "a1"), _rec("T2", "provider_error", "a2", graded=False))))
    ns = dict(runs="runs", dry_run=False, purge_logs=False, i_know_this_biases=False)
    # 默认只清 provider_error
    assert bench.cmd_retry(SimpleNamespace(status=None, **ns)) == 0
    assert [r["status"] for r in jl(f)] == ["exit1"]
    # 显式清 exit1 但不加确认 → 拒绝，文件不动
    assert bench.cmd_retry(SimpleNamespace(status="exit1", **ns)) == 2
    assert [r["status"] for r in jl(f)] == ["exit1"]
    ns["i_know_this_biases"] = True
    assert bench.cmd_retry(SimpleNamespace(status="exit1", **ns)) == 0
    assert jl(f) == [] and len(jl(out / "_forgotten.jsonl")) == 2


def test_r07_retry_default_and_flag_in_cli():
    p = subprocess.run([sys.executable, str(BENCH / "bench.py"), "retry", "--help"], capture_output=True,
                       text=True, encoding="utf-8", errors="replace", env=UTF8_ENV)
    flat = re.sub(r"\s+", "", p.stdout)
    assert "--i-know-this-biases" in p.stdout and "默认provider_error）" in flat


def test_r07_resampled_count_on_new_record(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"; out.mkdir()
    (out / "_forgotten.jsonl").write_text(json.dumps(_rec("T1", "exit1", "old1")) + "\n" +
                                          json.dumps(_rec("T1", "timeout", "old2")) + "\n")
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, dry_run=True, log=lambda *a: None)
    assert jl(next(out.glob("attempts_*.jsonl")))[-1]["resampled"] == 2


# ---------------------------------------------------------------- R-09 / R-18 / R-20 保真
# 审计 RT-06：双向比对后，合成配置里只允许出现 runner 路由/持久化基础行（白名单）或已停用行；
# 测试夹具用真实 headless 基础行（llm-deepseek/llm-pi-ai/agent-default-model/session-persistence-jsonl/storage-json/
# session-log-deepseek）而不是任意 filler 行。
DUMP_HEAD = ("- id: llm-deepseek\n  config:\n    baseURL: http://127.0.0.1:1\n"
             "- id: llm-pi-ai\n  config:\n    providers: {}\n"
             "- id: agent-default-model\n  config:\n    provider: demo\n"
             "- id: session-persistence-jsonl\n  config:\n    root: /tmp/s\n"
             "- id: storage-json\n  config:\n    root: /tmp/t\n"
             "- id: session-log-deepseek\n  disabled: true\n")


def test_r09_extra_config_keys_are_reported():
    prows = {"compaction-basic": {"id": "compaction-basic", "config": {"thresholdRatio": 0.5}}}
    dump = DUMP_HEAD + "- id: compaction-basic\n  config:\n    thresholdRatio: 0.5\n    keepRecent: 3\n"
    b = pf.compare(prows, dump, {}, {}, set())
    assert b["mismatch"] and "多出 config.keepRecent" in b["mismatch"][0][1]


def test_r09_non_ptc_preset_is_not_forced_to_ptc():
    prows = {"tool-executor-native": {"id": "tool-executor-native", "disabled": False},
             "tool-executor-ptc": {"id": "tool-executor-ptc", "disabled": True}}
    dump = (DUMP_HEAD + "- id: tool-executor-native\n  disabled: false\n"
            "- id: tool-executor-ptc\n  disabled: true\n")
    b = pf.compare(prows, dump, {}, {}, set())
    assert b["mismatch"] == [] and any(r == "tool-presentation" for r, _ in b["aligned"])
    # PTC 预设的执行器参数现在也比
    prows2 = {"tool-presentation": {"id": "tool-presentation", "config": {"mode": "ptc"}},
              "tool-executor-ptc": {"id": "tool-executor-ptc", "config": {"timeoutMs": 1000}}}
    dump2 = (DUMP_HEAD + "- id: tool-executor-native\n  disabled: true\n"
             "- id: tool-executor-ptc\n  disabled: false\n  config:\n    timeoutMs: 5000\n")
    b2 = pf.compare(prows2, dump2, {}, {}, set())
    assert [r for r, _ in b2["mismatch"]] == ["tool-executor-ptc"]


def test_r09_unknown_js_is_not_silently_false():
    v = pf.eff_disabled("JS:process.env.X === '1'")
    assert v not in (True, False)
    prows = {"tool-x": {"id": "tool-x", "disabled": "JS:process.env.X === '1'"}}
    b = pf.compare(prows, DUMP_HEAD + "- id: tool-x\n  disabled: false\n", {}, {}, set())
    assert [r for r, _ in b["mismatch"]] == ["tool-x"]


def test_r09_preset_cache_keyed_by_version(tmp_path):
    base = str(tmp_path / "presets.web.dump.txt")
    a = pf.cache_path(base, "dsh 0.2.2-rc.1", ["dsh"])
    b = pf.cache_path(base, "dsh 0.2.2-rc.3", ["dsh"])
    assert a and b and a != b and pf.cache_path(base, None) is None


def test_r09_find_preset_file_only_in_arm_profile(tmp_path, monkeypatch):
    home = tmp_path / "home"
    mine = home / "profiles" / "pA" / "node_modules" / "@x" / "plug" / "presets"
    other = home / "profiles" / "pB" / "node_modules" / "@x" / "plug" / "presets"
    for d in (mine, other):
        d.mkdir(parents=True)
    (other / "lean.patch.yml").write_text("other")
    cfg = {"dsh_home": str(home), "arms": {"a": {"profile": "pA"}}}
    assert pf.find_preset_file("lean", cfg, "a") is None      # 不会拿别的 profile 里的版本
    (mine / "lean.patch.yml").write_text("mine")
    assert Path(pf.find_preset_file("lean", cfg, "a")).read_text() == "mine"


def test_r09_setup_passes_config_to_fidelity():
    src = (BENCH / "bench.py").read_text(encoding="utf-8")
    assert '"--config", CONFIG, "--dsh-version"' in src


def test_factory_services_must_match_independent_profile(tmp_path):
    clean = ("- id: timer\n  name: factory-timer\n  config: {interval: 5}\n"
             "- id: session-log-deepseek\n  name: logger\n")
    cli = tmp_path / "factory.py"
    dump = clean + "- id: agent\n- id: data\n- id: tool-web\n"
    cli.write_text(
        "import os, sys\nfrom pathlib import Path\n"
        "assert not list(Path(os.environ['DSH_HOME']).iterdir())\n"
        "assert sys.argv[1:] == ['--profile','clean','--from-default-profile','headless','--dump-config']\n"
        f"print({dump!r})\n",
        encoding="utf-8")
    cfg = {"dsh_command": [sys.executable, str(cli)], "env": {"DSH_HOME": str(tmp_path)}}
    factory = pf.factory_headless_rows(cfg)
    actual = clean + "  config: {enabled: false}\n"
    assert not pf.compare({}, actual, {}, factory=factory)["mismatch"]
    for changed, rid in (
        (actual.replace("factory-timer", "replacement"), "timer"),
        (actual.replace("interval: 5", "interval: 6"), "timer"),
        (actual + "- id: new-plugin\n", "new-plugin"),
        (actual.replace("false", "true"), "session-log-deepseek"),
        (actual.replace("false", "0"), "session-log-deepseek"),
        (clean, "session-log-deepseek"),
    ):
        assert [r for r, _ in pf.compare({}, changed, {}, factory=factory)["mismatch"]] == [rid]
    assert pf.compare({"timer": {"config": {"interval": 9}}}, actual, {}, factory=factory)["mismatch"]
    cli.write_text("print('- id: timer')\n", encoding="utf-8")
    with pytest.raises(ValueError, match="headless"):
        pf.factory_headless_rows(cfg)


def test_r18_absent_allow_is_separate_from_allow():
    prows = {"tool-office": {"id": "tool-office"}}
    dump = DUMP_HEAD
    allow_only = pf.compare(prows, dump, {"tool-office": {"reason": "r"}}, {}, set())
    assert [r for r, _ in allow_only["mismatch"]] == ["tool-office"]          # allow 不能放行整行缺席
    absent = pf.compare(prows, dump, {}, {"tool-office": {"reason": "headless 没有"}}, set())
    assert absent["mismatch"] == [] and [r for r, _ in absent["allowed"]] == ["tool-office"]


def test_r18_custom_skill_dirs_allowed_per_key_only():
    pol = pf.load_policy(pf.ALLOW_FILE, "dsh 0.2.2-rc.3")
    prows = {"skill-filesystem": {"id": "skill-filesystem", "config": {"customSkillDirs": ["~/a"], "maxSkills": 5}}}
    ok_dump = DUMP_HEAD + "- id: skill-filesystem\n  config:\n    customSkillDirs: []\n    maxSkills: 5\n"
    b = pf.compare(prows, ok_dump, pol["allow"], pol["absent_allow"], pol["web_only"])
    assert b["mismatch"] == [] and [r for r, _ in b["allowed"]] == ["skill-filesystem"]
    bad_dump = DUMP_HEAD + "- id: skill-filesystem\n  config:\n    customSkillDirs: []\n    maxSkills: 9\n"
    b = pf.compare(prows, bad_dump, pol["allow"], pol["absent_allow"], pol["web_only"])
    assert [r for r, _ in b["mismatch"]] == ["skill-filesystem"] and "maxSkills" in b["mismatch"][0][1]
    b = pf.compare({"tool-office": {"id": "tool-office"}}, DUMP_HEAD, pol["allow"], pol["absent_allow"], pol["web_only"])
    assert b["mismatch"] == []


def test_r20_policy_selected_by_dsh_version(tmp_path):
    assert pf.load_policy(pf.ALLOW_FILE, "dsh 0.2.2-rc.1")["id"] == "dsh-0.2.2-rc"
    with pytest.raises(pf.PolicyError):
        pf.load_policy(pf.ALLOW_FILE, "dsh 9.9.9")
    with pytest.raises(pf.PolicyError):
        pf.load_policy(pf.ALLOW_FILE, "no version here")
    bad = tmp_path / "a.yml"
    bad.write_text("sections:\n  - id: s\n    versions: ['1.*']\n    allow:\n      x: {keys: [k]}\n")
    with pytest.raises(pf.PolicyError):
        pf.load_policy(str(bad), "1.0.0")            # 没写理由的放行条目不接受
    for name in ("DEFAULT_ALLOW", "WEB_ONLY", "FACTORY_PERSONA_PREFIX"):
        assert not re.search(r"^%s = [{\"]" % name, (BENCH / "preset_fidelity.py").read_text(encoding="utf-8"), re.M)


def test_r20_cli_fails_closed_on_unknown_version(tmp_path):
    dump = tmp_path / "d.txt"
    dump.write_text(DUMP_HEAD)
    pfile = tmp_path / "p.yml"
    pfile.write_text("- insert:\n  - config:\n      id: x\n      plugins: []\n")
    p = subprocess.run([sys.executable, str(BENCH / "preset_fidelity.py"), "--arm", "a", "--preset", "x",
                        "--preset-file", str(pfile), "--dump", str(dump), "--dsh-version", "dsh 9.9.9",
                        "--config", str(tmp_path / "none.json")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV)
    assert p.returncode == 2 and "9.9.9" in p.stdout
    p = subprocess.run([sys.executable, str(BENCH / "preset_fidelity.py"), "--arm", "a", "--preset", "x",
                        "--preset-file", str(pfile), "--dump", str(dump), "--dsh-version", "dsh 0.2.2-rc.3",
                        "--config", str(tmp_path / "none.json")],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV)
    assert p.returncode == 0, p.stdout + p.stderr


# ---------------------------------------------------------------- R-10 calibrate
def test_r10_calibrate_keeps_suite_role(tmp_path):
    import grade_runs

    tasks = tmp_path / "tasks"
    spec = {"A": "main", "B": "suite", "C": "reserve"}
    for tid, role in spec.items():
        (tasks / tid / "workspace").mkdir(parents=True)
        (tasks / tid / "task.json").write_text(json.dumps({"task_id": tid, "grader": "exact_int", "source": "s",
                                                           "dimension": "d", "prompt": "p", "role": role,
                                                           "batch": "plugin_v1" if role == "suite" else "base"}),
                                               encoding="utf-8")
    runs = tmp_path / "pre"; runs.mkdir()
    lines = []
    for tid in spec:
        sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / tid)), str(tasks / tid))
        gid = grade_runs._expected_grading_id(tasks / tid)
        for rep in (0, 1):
            lines.append(dict(_rec(tid, "ok", f"{tid}{rep}", sha=sha, rep=rep), unverified=False, resampled=0,
                              host="linux", model="m", experiment={"id": "pre", "model": "m"}, grading_id=gid,
                              **{"pass": True, "detail": {}}))
    for r in lines:
        integrity.append_jsonl(runs / "usage_std.jsonl", dict(tag=r["rid"], status=200, resp_model="m",
                                                             input_tokens=10, output_tokens=1))
    (runs / "results_std_r0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    before_b = (tasks / "B" / "task.json").read_text(encoding="utf-8")
    p = subprocess.run([sys.executable, str(BENCH / "calibrate.py"), "--tasks", str(tasks), "--runs", str(runs),
                        "--arm", "std", "--out", str(tmp_path / "final.json"), "--apply"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV)
    assert p.returncode in (0, None), p.stdout + p.stderr
    assert (tasks / "B" / "task.json").read_text(encoding="utf-8") == before_b
    assert json.loads((tasks / "A" / "task.json").read_text(encoding="utf-8"))["role"] == "main"
    assert json.loads((tasks / "C" / "task.json").read_text(encoding="utf-8"))["role"] == "dropped"


# ---------------------------------------------------------------- R-11 事后筛查
def test_r11_relative_and_bare_rid_and_full_scan(tmp_path):
    me, other = "aaaaaaaaaaaa", "bbbbbbbbbbbb"
    f = tmp_path / "ev.jsonl"
    f.write_text('{"cmd": "ls ../.."}\n')
    assert run_bench.post_scan([str(f)], me, (run_bench.PARENT_RX,), ())
    f.write_text('{"out": "see ' + other + '/work"}\n')
    assert run_bench.post_scan([str(f)], me, (), {me, other})
    assert run_bench.post_scan([str(f)], other, (), {other}) is None          # 自己的 ID 不算
    f.write_text('{"cmd": "cat ..\\\\..\\\\' + other + '\\\\work\\\\ANSWER.txt"}\n')
    assert run_bench.post_scan([str(f)], me, (run_bench.PARENT_RX,), ())
    f.write_text('{"cmd": "cd ../src && ls ../"}\n')
    assert run_bench.post_scan([str(f)], me, (run_bench.PARENT_RX,), {me}) is None
    big = tmp_path / "big.txt"
    with open(big, "w") as fh:
        fh.write("cat ../../x/work/ANSWER.txt\n")
        fh.write("x" * 3_000_000)
    assert run_bench.post_scan([str(big)], me, (run_bench.PARENT_RX,), ())  # 前 2 MB 之外（文件开头）也扫到


# ---------------------------------------------------------------- R-12 DSHB_* 剥离
def test_r12_private_prefix_env_is_stripped(tmp_path, monkeypatch):
    monkeypatch.setenv("DSHB_KEY", "plain-value-xyz")
    monkeypatch.setenv("DSHB_NODEKIT", "/opt/k")
    monkeypatch.setenv("DSHBENCH_SKIP_JS_CACHE", "1")
    monkeypatch.setenv("NEUTRAL_VAR", "ok")
    env = isolation.clean_env({"llm_provider": "deepseek", "env": {"DSHB_MIN_PAIRS": "3"}}, str(tmp_path), leakcheck.RX)
    assert not [k for k in env if k.upper().startswith(("DSHB_", "DSHBENCH_"))]
    assert env["NEUTRAL_VAR"] == "ok"


# ---------------------------------------------------------------- R-14 docker
def test_r14_docker_cmd_isolation(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = {"llm_provider": "deepseek", "dsh_home": str(tmp_path / "h"), "env": {"DSHB_KEY": "x"}}
    env = {"DEEPSEEK_API_KEY": "sk-secret-123", "DSH_PERMISSION_MODE": "danger-full-access"}
    cmd = isolation.docker_cmd(cfg, "rid", "pA", "/w", "/s", ["/s/c/1.yml"], env, "prompt",
                               net=isolation.net_for_port(8701))
    joined = " ".join(cmd)
    assert "sk-secret-123" not in joined and "DEEPSEEK_API_KEY" in cmd
    assert cmd[cmd.index("--network") + 1] == "wk-int-8701"
    assert any(x.endswith(":/srv/h/profiles/pA:ro") for x in cmd)
    assert not any(x.endswith(":/srv/h") for x in cmd)                     # 整个 DSH_HOME 不再可写挂进去
    assert "DSHB_KEY" not in joined
    cli_env = isolation.docker_cli_env(cfg, env)
    assert cli_env["DEEPSEEK_API_KEY"] == "sk-secret-123"
    with pytest.raises(SystemExit, match="unverified"):
        isolation.docker_home_mounts(dict(cfg, docker_home_mount="rw"), "pA")
    rw = isolation.docker_cmd(dict(cfg, docker_home_mount="rw", _unverified=True), "rid", "pA", "/w", "/s", [], env, "p")
    assert any(x.endswith(":/srv/h/profiles/pA:rw") for x in rw)
    assert not any(x.endswith(":/srv/h") for x in rw)


def test_r14_proxy_network_per_slot(monkeypatch):
    calls = []

    def fake_docker(*args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=1 if args[:2] == ("network", "inspect") else 0, stdout="", stderr="")
    monkeypatch.setattr(isolation, "docker", fake_docker)
    seen_env = {}

    def fake_env(args, extra=None, timeout=600):
        calls.append(("run",) + tuple(args)); seen_env.update(extra or {})
    monkeypatch.setattr(isolation, "_docker_env", fake_env)
    name = isolation.docker_start_proxy(8702, "/logs", "u.jsonl", "https://x", tag_token="Zq9Xv7")
    assert ("network", "create", "--internal", "wk-int-8702") in calls
    run = next(c for c in calls if c[0] == "run")
    assert "Zq9Xv7" not in " ".join(run) and "--tag-token-env" in run
    assert seen_env == {"WK_TAG_TOKEN": "Zq9Xv7"}   # 令牌只经 docker CLI 的环境传进去
    assert ("network", "connect", "--alias", "px8702", "wk-int-8702", name) in calls
    isolation.docker_stop_proxy(name)
    assert ("network", "rm", "wk-int-8702") in calls


# ---------------------------------------------------------------- R-15 / R-16 / R-17 开跑前检查
def test_r15_inline_env_parallel_refused(tmp_path):
    cfg = slot_cfg(tmp_path, max_parallel=4)
    errs = bench.run_precheck(cfg, [("std", [0])], False, "inline")
    assert errs and "inline" in errs[0]
    assert bench.run_precheck(dict(cfg, max_parallel=1), [("std", [0])], False, "inline") == []
    assert bench.run_precheck(cfg, [("std", [0])], False, "after") == []


def test_r16_run_dir_lock(tmp_path):
    a, b = bench.RunLock(str(tmp_path)), bench.RunLock(str(tmp_path))
    assert a.acquire() is True
    try:
        assert b.acquire() is False
    finally:
        a.release()
    assert b.acquire() is True
    b.release()


def test_r16_run_slots_exits_2_when_locked(tmp_path, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"
    lock = bench.RunLock(str(out))
    assert lock.acquire()
    try:
        with pytest.raises(SystemExit) as ei:
            bench.run_slots(slot_cfg(tmp_path), [("std", [0])], "all", str(out), tasks_dir=str(tasks))
        assert ei.value.code == 2
    finally:
        lock.release()


def test_r17_path_hazards(tmp_path):
    # 判分线（下游 #3 / G-20）把关键词拆成硬拦截 / 软提示两级后，包目录名 dsh-bench-v1.3.0 只是软词：
    # 放在包下面的路径记 suspect（事后筛查会疑似偷看），命中硬词（判分产物 / 答案）的路径才 block。
    pkg = tmp_path / "dsh-bench-v1.3.0"
    pkg.mkdir()
    cfg = {"work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"), "dsh_home": str(pkg / "home")}
    hz = isolation.path_hazards(cfg, leakcheck.RX, [sys.executable, str(pkg / "dsh.js")], root=str(pkg))
    names = {(lvl, n) for lvl, n, _, _ in hz}
    assert names == {("suspect", "dsh_home"), ("suspect", "dsh 命令参数")}
    assert not any(n in ("work_root", "state_root") for _, n in names)        # 包根目录名本身不拦中性运行目录
    hard = tmp_path / "dshb_grade"; hard.mkdir()
    hz_hard = isolation.path_hazards(dict(cfg, dsh_home=str(hard / "home")), leakcheck.RX,
                                     [sys.executable, str(hard / "dsh.js")], root=str(pkg))
    names_hard = {(lvl, n) for lvl, n, _, _ in hz_hard}
    assert ("block", "dsh_home") in names_hard and ("block", "dsh 命令参数") in names_hard
    neutral = tmp_path / "e1pkg"; neutral.mkdir()
    hz2 = isolation.path_hazards(dict(cfg, dsh_home=str(neutral / "home")), leakcheck.RX, None, root=str(neutral))
    assert [(l, n) for l, n, _, _ in hz2] == [("suspect", "dsh_home")]


def test_r17_run_precheck_blocks_and_venv_detected(tmp_path, monkeypatch):
    pkg = tmp_path / "dsh-bench-v1.3.0"
    venv = pkg / ".venv" / "bin"
    venv.mkdir(parents=True)
    (venv / "python").write_text("")
    monkeypatch.setattr(bench, "ROOT", str(pkg))
    # 审计 RT-09：README 口径是「放在测试包目录下面，doctor 报 ✘，开跑前直接拒绝」——suspect（包内路径）也拒绝
    errs_suspect = bench.run_precheck(slot_cfg(tmp_path, dsh_home=str(pkg / "home")), [("std", [0])], False, "after")
    assert errs_suspect and "dsh_home" in errs_suspect[0] and "包目录" in errs_suspect[0]
    assert bench.run_precheck(slot_cfg(tmp_path), [("std", [0])], False, "after") == []  # 中性路径不拦
    # 命中硬词的路径开跑前就拦
    cfg = slot_cfg(tmp_path, dsh_home=str(tmp_path / "hidden_tests" / "home"))
    errs = bench.run_precheck(cfg, [("std", [0])], False, "after")
    assert errs and "dsh_home" in errs[0]
    # 包内 venv（软词路径）不再被剥出 agent 的 PATH（下游 #3）；硬词路径里的仍会被剥
    hard_bin = tmp_path / "dshb_grade" / "bin"; hard_bin.mkdir(parents=True)
    monkeypatch.setenv("PATH", os.pathsep.join([str(venv), str(hard_bin), os.environ.get("PATH", "")]))
    stripped = isolation.stripped_path_entries(leakcheck.RX)
    assert str(venv) not in stripped and str(hard_bin) in stripped


def test_r17_doctor_hint_is_accurate():
    src = (BENCH / "bench.py").read_text(encoding="utf-8")
    assert "每次运行都跑不成" not in src
    assert "包根目录名只是提示，不会单独拦运行" in src
    assert "开跑前 run_precheck 会直接拒绝" in src


# ---------------------------------------------------------------- R-19 reasoning effort
def test_r19_reasoning_effort_written_to_run_layer(tmp_path):
    cfg = {"llm_provider": "openai", "model": "deepseek-v4.1-flash-1017", "reasoning_effort": "max",
           "arms": {"std": {"patches": []}}}
    run = isolation.materialize_patches(cfg, "std", str(tmp_path), "http://127.0.0.1:1", "/s", "/t")[-1]
    text = Path(run).read_text(encoding="utf-8")
    import yaml
    doc = yaml.safe_load(text)
    adm = next(r for r in doc if r["id"] == "agent-default-model")
    assert adm["config"]["reasoningEffort"] == "max"
    model = next(r for r in doc if r["id"] == "llm-pi-ai")["config"]["providers"]["openai-compat"]["models"][0]
    assert model["reasoningEfforts"] == ["max"]
    ds = isolation.materialize_patches(dict(cfg, llm_provider="deepseek", reasoning_effort="high"), "std",
                                       str(tmp_path / "d"), "http://127.0.0.1:1", "/s", "/t")[-1]
    assert "reasoningEffort: high" in Path(ds).read_text(encoding="utf-8")
    with pytest.raises(SystemExit):
        isolation.reasoning_spec({"reasoning_effort": "max", "reasoning_efforts": ["high"]})
    assert not leakcheck.RX.search(text.replace("127.0.0.1", ""))


def test_r19_experiment_records_effort(tmp_path, monkeypatch):
    monkeypatch.setattr(isolation, "profiles_file", lambda: str(tmp_path / "none.json"))
    base = {"llm_provider": "deepseek", "arms": {}, "dsh_home": str(tmp_path)}
    e0 = provenance.experiment(base, "v", "l")
    assert e0["reasoning_effort"] is None and e0["reasoning_effort_mode"] == "provider-default"
    assert e0["reasoning_effort_label"] == "provider 默认档"
    e1 = provenance.experiment(dict(base, reasoning_effort="max"), "v", "l")
    assert e1["reasoning_effort"] == "max" and e1["id"] != e0["id"]
    assert provenance.experiment(dict(base, reasoning_effort=None), "v", "l")["id"] == e0["id"]


def test_r19_config_examples_have_key():
    for f in [ROOT / "config.example.json", *sorted((ROOT / "configs").glob("*.json"))]:
        d = json.loads(f.read_text(encoding="utf-8"))
        assert "reasoning_effort" in d and "reasoning_efforts" in d, f


# ---------------------------------------------------------------- R-22 / R-23 doctor 与 setup
def test_r22_pool_summary_separates_pool_and_total():
    pool = [{"task_id": f"m{i}", "role": "main"} for i in range(3)] + [{"task_id": "r0", "role": "reserve"}]
    allt = pool + [{"task_id": "s0", "role": "suite", "batch": "plugin_v1"}]
    s = bench.pool_summary(pool, allt)
    assert "候选池 4 题" in s and "题目目录共 5 题" in s and "plugin_v1 套件 1 题" in s


def _fake_npm(tmp_path, body):
    p = tmp_path / "npm_fake.py"
    p.write_text(body, encoding="utf-8")
    return [sys.executable, str(p)]


def test_r23_npm_timeout_is_caught_with_heartbeat(tmp_path, capsys):
    pkg = tmp_path / "package.json"; pkg.write_text("{}")
    npm = _fake_npm(tmp_path, "import time; time.sleep(30)\n")
    t0 = time.time()
    ok = bench.preinstall_js(str(pkg), heartbeat=0.3, timeout=1, npm=npm, kit=str(tmp_path / "kit"))
    out = capsys.readouterr().out
    assert ok is False and time.time() - t0 < 20
    assert "仍在安装" in out and "超过 1 s" in out and "[1/3]" in out


def test_r23_npm_success_prints_stages(tmp_path, capsys):
    pkg = tmp_path / "package.json"; pkg.write_text("{}")
    npm = _fake_npm(tmp_path, "import os\nos.makedirs('node_modules/jest/bin', exist_ok=True)\n"
                              "open('node_modules/jest/bin/jest.js','w').write('x')\n")
    assert bench.preinstall_js(str(pkg), heartbeat=5, timeout=60, npm=npm, kit=str(tmp_path / "kit")) is True
    out = capsys.readouterr().out
    assert "[2/3]" in out and "[3/3]" in out


def test_r23_setup_uses_preinstall():
    src = (BENCH / "bench.py").read_text(encoding="utf-8")
    assert 'preinstall_js(os.path.join(HERE, "..", "docker", "nodekit-package.json"))' in src


def test_usage_keeps_stream_options_and_survives_torn_tail(openai_proxy, monkeypatch):
    srv, log = openai_proxy
    srv.inject_usage = True
    log.write_bytes(b'{"broken":')
    logged = threading.Event()
    append = integrity.append_jsonl

    def record(*args, **kwargs):
        append(*args, **kwargs)
        logged.set()

    monkeypatch.setattr(integrity, "append_jsonl", record)
    body = b'{"model":"m","stream":true,"stream_options":{"other":123}}'
    assert _post(srv.server_address[1], "/v1/chat/completions", body) == 200
    assert srv.test_upstream.request_body["stream_options"] == {"other": 123, "include_usage": True}
    assert logged.wait(timeout=5)
    assert [r["prompt_tokens"] for r in integrity.iter_jsonl(log)] == [10000]


def test_missing_work_is_a_grading_failure_not_a_new_draw(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"
    cfg = slot_cfg(tmp_path, grading="after")
    calls = []
    monkeypatch.setattr(run_bench, "run_proc", lambda *a, **kw: calls.append(1) or "ok")
    args = (cfg, "std", [0], "all", str(tasks), str(out), 1)
    run_bench.run_slot(*args)
    attempt = jl(next(out.glob("attempts_*.jsonl")))[0]
    assert attempt["status"] == "ok"
    error = dict(attempt, status="work_missing", graded=False, graded_at=attempt["ts"] + 1,
                 detail={"grader_error": "work_missing"}, **{"pass": False})
    integrity.append_jsonl(str(out / "results_std_r0.jsonl"), error)
    run_bench.run_slot(*args)
    assert calls == [1]
    key = ("std", "T1", 0)
    latest = bench.latest_records(str(out), prefer_attempt=True)
    assert latest[key] == attempt
    assert bench._verify_graded_results(str(out), [key], latest) == ([], [key])


@pytest.mark.parametrize("status", ["timeout", "exit7"])
def test_inline_grade_and_resume_keep_failed_attempt(tmp_path, quiet_slot, monkeypatch, status):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"
    cfg = slot_cfg(tmp_path, grading="inline")
    calls = []
    monkeypatch.setattr(run_bench, "run_proc", lambda *a, **kw: calls.append(1) or status)
    monkeypatch.setattr(run_bench.grade, "grade", lambda *a, **kw: {"pass": True, "frac": 1, "detail": {}})
    for _ in range(2):
        run_bench.run_slot(cfg, "std", [0], "all", str(tasks), str(out), 1)
    result, = jl(next(out.glob("results_*.jsonl")))
    assert calls == [1] and result["status"] == status
    assert (result["pass"], result["frac"], result["detail"]["artifact_pass"]) == (False, 0, True)


def test_resampling_cannot_cross_experiment_or_task_version(tmp_path, quiet_slot):
    tasks = make_suite(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / "T1")))
    record = dict(_rec("T1", "timeout", "one", sha=sha), experiment={"id": "exp-1"})
    for item in (record, dict(record, graded_at=2), dict(record, rid="other", experiment={"id": "exp-2"}),
                 dict(record, rid="previous", task_sha="old")):
        integrity.append_jsonl(str(out / "_forgotten.jsonl"), item)
    run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(tasks), str(out), 1, dry_run=True)
    assert jl(next(out.glob("attempts_*.jsonl")))[-1]["resampled"] == 1


def test_recheck_inline_exception_must_not_trigger_another_model_call(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    (tasks / 'T1' / 'hidden').mkdir()
    (tasks / 'T1' / 'hidden' / 'answer.json').write_text('{"answer": 2}')
    out = tmp_path / 'runs'
    cfg = slot_cfg(tmp_path, grading='inline', keep_workdirs='delete')
    calls = []

    def answer(cmd, wdir, *args, **kwargs):
        calls.append(1)
        (Path(wdir) / 'ANSWER.txt').write_text('2')
        return 'ok'

    def unavailable(*args, **kwargs):
        raise OSError('temporary grading failure')

    monkeypatch.setattr(run_bench, 'run_proc', answer)
    monkeypatch.setattr(run_bench.grade, 'grade', unavailable)
    for _ in range(2):
        run_bench.run_slot(cfg, 'std', [0], 'all', str(tasks), str(out), 1)
    assert calls == [1]
    failed, = jl(next(out.glob('results_*.jsonl')))
    assert failed['status'] == 'ok' and 'grader_error' in failed['detail']
    assert (out / '_logs' / failed['rid'] / 'work' / 'ANSWER.txt').read_text() == '2'
    subprocess.run([sys.executable, str(BENCH / 'grade_runs.py'), '--tasks', str(tasks), '--runs', str(out)],
                   check=True, timeout=30)
    success, = [r for fp in out.glob('results_*.jsonl') for r in jl(fp)]
    assert success['rid'] == failed['rid'] and success['pass'] is True


def test_recheck_retry_exit_code_is_exact_and_provider_fault_is_not_resampling(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, 'ROOT', str(tmp_path))
    out = tmp_path / 'runs'
    out.mkdir()
    log = out / 'attempts_std_r0.jsonl'
    for item in [_rec('T1', 'provider_error', 'P', graded=False), _rec('T2', 'exit1', 'A'),
                 _rec('T3', 'exit12', 'B'), _rec('T4', 'exit-9', 'C')]:
        integrity.append_jsonl(str(log), item)
    args = SimpleNamespace(runs='runs', dry_run=False, purge_logs=False, i_know_this_biases=True, status='provider_error')
    assert bench.cmd_retry(args) == 0
    args.status = 'exit1'
    assert bench.cmd_retry(args) == 0
    assert [r['rid'] for r in jl(log)] == ['B', 'C']
    assert run_bench.forgotten_counts(str(out), 'std', 'exp-1', {'T1': 'x', 'T2': 'x'}) == {('T2', 0): 1}


def test_recheck_pinned_stage_verifies_each_success_not_just_one_tag(tmp_path):
    tasks = make_suite(tmp_path)
    out = tmp_path / 'runs'
    out.mkdir()
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / 'T1')))
    results = out / 'attempts_std_r0.jsonl'
    for rep in (0, 1):
        integrity.append_jsonl(str(results), _rec('T1', 'ok', str(rep), sha=sha, rep=rep))
    usage = out / 'usage_std_r0.jsonl'
    cfg = {'model_version_expected': 'm'}
    args = (cfg, [('std', [0, 1])], str(out))
    assert not bench.stage_summary(*args, split='all', tasks_dir=str(tasks))
    integrity.append_jsonl(str(usage), {'tag': '0', 'status': 200, 'resp_model': 'm'})
    assert not bench.stage_summary(*args, split='all', tasks_dir=str(tasks))
    integrity.append_jsonl(str(usage), {'tag': '1', 'status': 201, 'resp_model': 'm'})
    assert bench.stage_summary(*args, split='all', tasks_dir=str(tasks))


def test_recheck_overlapping_stages_refused_before_start(monkeypatch):
    cfg = {'arms': {'std': {}}, 'stages': {'stage1': {'rep_from': 0, 'rep_to': 3},
                                           'stage2': {'rep_from': 2, 'rep_to': 5}}}
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'gated', lambda *_: pytest.fail('should reject overlapping plan first'))
    assert bench.cmd_stage(SimpleNamespace(), 'stage2') == 2


@pytest.mark.parametrize('second, start', [('std', 3), ('B', 2)])
def test_recheck_adjacent_or_different_arms_are_schedulable(monkeypatch, second, start):
    cfg = {'arms': {'std': {}, 'B': {}}, 'final_stage': 'stage2', 'stages': {
        'stage1': {'arms': ['std'], 'rep_from': 0, 'rep_to': 3},
        'stage2': {'arms': [second], 'rep_from': start, 'rep_to': 5}}}
    monkeypatch.setattr(bench, 'cfg_load', lambda: cfg)
    monkeypatch.setattr(bench, 'gated', lambda c, a: c)
    monkeypatch.setattr(bench.run_bench, 'prepare_experiment', lambda c: c)
    plans = []
    monkeypatch.setattr(bench, 'run_slots', lambda c, plan, *a, **kw: plans.extend(plan) or False)
    assert bench.cmd_stage(SimpleNamespace(no_gate=True), 'stage2') == 1
    assert plans == [(second, list(range(start, 5)))]


@pytest.mark.parametrize("tag,accepted", [(None, False), ([], False), (" ", False), ("cur", False), ("past", True)])
def test_stage_requires_attributable_recovered_usage(tmp_path, tag, accepted):
    tasks = make_suite(tmp_path)
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / 'T1')))
    integrity.append_jsonl(str(tmp_path / 'attempts_std_r0.jsonl'), _rec('T1', 'ok', 'cur', sha=sha))
    usage = str(tmp_path / 'usage_std.jsonl')
    integrity.append_jsonl(usage, {'tag': 'cur', 'status': 200, 'resp_model': 'm'})
    integrity.append_jsonl(usage, {'tag': tag, 'status': 200, 'resp_model': 'm', 'log_write_failed': 'disk full'})
    assert bench.stage_summary({'model_version_expected': 'm'}, [('std', [0])], str(tmp_path),
                               split='all', tasks_dir=str(tasks)) is accepted


def test_recheck_pinned_stage_rejects_shared_tag_and_accepts_timeout_without_response(tmp_path):
    tasks = make_suite(tmp_path)
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / 'T1')))
    results = tmp_path / 'attempts_std_r0.jsonl'
    integrity.append_jsonl(str(results), _rec('T1', 'ok', 'cur', sha=sha))
    integrity.append_jsonl(str(results), _rec('T1', 'timeout', 'slow', sha=sha, rep=1))
    integrity.append_jsonl(str(tmp_path / 'usage_std.jsonl'), {'tag': 'cur', 'status': 200, 'resp_model': 'm'})
    args = ({'model_version_expected': 'm'}, [('std', [0, 1])], str(tmp_path))
    assert bench.stage_summary(*args, split='all', tasks_dir=str(tasks))
    integrity.append_jsonl(str(results), dict(_rec('T1', 'ok', 'past', sha=sha), tag='cur', experiment={'id': 'other'}))
    assert not bench.stage_summary(*args, split='all', tasks_dir=str(tasks))


@pytest.mark.parametrize('event, expected', [
    ({'type': 'final', 'reason': {'kind': 'error', 'error': {
        'code': 'TRANSPORT', 'message': 'DeepSeek Messages transport failed'}}}, 'provider_error'),
    ({'type': 'final', 'reason': {'kind': 'error', 'error': {
        'code': 'MALFORMED_RESPONSE', 'message': 'DeepSeek Messages stream: message_stop without settled blocks and stop reason'}}}, 'provider_error'),
    ({'type': 'final', 'reason': {'kind': 'error', 'error': {
        'code': 'MALFORMED_RESPONSE', 'message': 'invalid tool argument'}}}, 'exit1'),
    ({'type': 'final', 'reason': {'kind': 'error', 'error': {'code': 'INVALID_REQUEST', 'status': 400}}}, 'exit1'),
    ({'type': 'tool_result', 'data': {'status': 503, 'output': 'too many requests'}}, 'exit1'),
    ({'type': 'final', 'text': 'TRANSPORT: too many requests'}, 'exit1'),
    ({'type': 'final', 'reason': {'kind': 'error', 'error': {'code': 'RATE_LIMITED', 'status': 429}}}, 'provider_error'),
])
def test_provider_errors_come_from_cli_not_answer_text(tmp_path, quiet_slot, monkeypatch, event, expected):
    tasks = make_suite(tmp_path)

    def fail(cmd, cwd, env, timeout, out_path, err_path, **kwargs):
        Path(out_path).write_text(json.dumps(event) + '\n', encoding='utf-8')
        Path(err_path).write_text('', encoding='utf-8')
        return 'exit1'
    monkeypatch.setattr(run_bench, 'run_proc', fail)
    out = tmp_path / 'out'
    run_bench.run_slot(slot_cfg(tmp_path, provider_retry=0), 'std', [0], 'all', str(tasks), str(out), 1)
    rec = jl(next(out.glob('attempts_*.jsonl')))[-1]
    assert rec['status'] == expected
    assert rec['graded'] is (expected == 'exit1')


class _JumpingClock:
    """模拟宿主校时；日志时间向后跳，不改变实际执行时长。"""
    elapsed = 0.0

    def time(self):
        return 1700000000.0 - self.elapsed * 10

    def monotonic(self):
        return self.elapsed

    def sleep(self, seconds):
        self.elapsed += seconds


def test_elapsed_time_survives_clock_adjustment(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    clock = _JumpingClock()
    monkeypatch.setattr(run_bench, 'time', clock)
    monkeypatch.setattr(run_bench, 'gate_wait', lambda: clock.sleep(0.5))
    monkeypatch.setattr(run_bench, 't_sleep', lambda *a: clock.sleep(1.5))
    attempts = iter([(0.5, 'exit1'), (2, 'ok')])

    def run(cmd, cwd, env, timeout, out_path, err_path, **kwargs):
        duration, status = next(attempts)
        clock.sleep(duration)
        Path(out_path).write_text('', encoding='utf-8')
        Path(err_path).write_text('too many requests' if status == 'exit1' else '', encoding='utf-8')
        return status

    monkeypatch.setattr(run_bench, 'run_proc', run)
    out = tmp_path / 'out'
    run_bench.run_slot(slot_cfg(tmp_path), 'std', [0], 'all', str(tasks), str(out), 1)
    rec = jl(next(out.glob('attempts_*.jsonl')))[-1]
    assert rec['ts'] == 1700000000.0 and rec['attempt_windows'][0][0] == 1699999995.0
    assert rec['wall_s'] == 2 and rec['attempts_wall_s'] == [0.5, 2]
    assert rec['queue_s'] == 1 and rec['backoff_s'] == 1.5


def test_retry_releases_permit_and_does_not_inherit_session(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    gate = bench.Gate({'_no_gate': True, 'max_parallel': 1}, str(tmp_path))
    monkeypatch.setattr(run_bench, 'GATE', gate)
    inherited, available = [], []

    def sleep(*args):
        available.append(gate.sem.acquire(blocking=False))
        if available[-1]:
            gate.sem.release()

    def run(cmd, cwd, env, timeout, out_path, err_path, **kwargs):
        state = tmp_path / 'st' / Path(cwd).parent.name
        files = [state / path / 'previous' for path in ('s', 't')]
        inherited.append(any(p.exists() for p in files))
        for p in files:
            p.write_text('partial', encoding='utf-8')
        Path(out_path).write_text('', encoding='utf-8')
        Path(err_path).write_text('too many requests' if len(inherited) == 1 else '', encoding='utf-8')
        return 'exit1' if len(inherited) == 1 else 'ok'

    monkeypatch.setattr(run_bench, 'run_proc', run)
    monkeypatch.setattr(run_bench, 't_sleep', sleep)
    run_bench.run_slot(slot_cfg(tmp_path), 'std', [0], 'all', str(tasks), str(tmp_path / 'out'), 1)
    assert inherited == [False, False]
    assert available == [True]
    assert gate.sem.acquire(blocking=False) and not gate.sem.acquire(blocking=False)


def test_gate_failure_never_starts_a_process(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    gate = bench.Gate({'_no_gate': True}, str(tmp_path))
    def fail():
        raise RuntimeError("gate unavailable")
    monkeypatch.setattr(gate, 'wait', fail)
    monkeypatch.setattr(run_bench, 'GATE', gate)
    monkeypatch.setattr(run_bench, 'run_proc', lambda *a, **kw: pytest.fail('started without a permit'))
    out = tmp_path / 'out'
    run_bench.run_slot(slot_cfg(tmp_path), 'std', [0], 'all', str(tasks), str(out), 1)
    rec = jl(next(out.glob('attempts_*.jsonl')))[-1]
    assert rec['status'] == 'crash' and 'gate unavailable' in rec['detail']['error']


def test_gate_stop_while_waiting_returns_permit(tmp_path, monkeypatch):
    gate = bench.Gate({'_no_gate': True, 'max_parallel': 1}, str(tmp_path))
    acquire = gate.sem.acquire

    def stopped(**kwargs):
        gate._stop.set()
        return acquire(**kwargs)

    monkeypatch.setattr(gate.sem, 'acquire', stopped)
    assert gate.wait() is False
    assert acquire(blocking=False) and not acquire(blocking=False)


def test_proxy_duration_uses_monotonic_clock(openai_proxy, monkeypatch):
    server, log = openai_proxy
    ticks = iter([1000.0, 900.0])
    elapsed = iter([1.0, 1.375])
    monkeypatch.setattr(usage_proxy, 'time', SimpleNamespace(time=lambda: next(ticks), monotonic=lambda: next(elapsed)))
    logged = threading.Event()
    append = integrity.append_jsonl

    def record(*args, **kwargs):
        append(*args, **kwargs)
        logged.set()

    monkeypatch.setattr(integrity, 'append_jsonl', record)
    assert _post(server.server_port, '/v1/chat/completions', b'{"model":"m"}') == 200
    assert logged.wait(timeout=5)
    row = jl(log)[0]
    assert row['ts'] == 1000 and row['dur_s'] == 0.375


@pytest.mark.parametrize('failure', ['events', 'move', 'ledger'])
def test_archive_failure_keeps_answer_without_resampling(tmp_path, quiet_slot, monkeypatch, failure):
    tasks = make_suite(tmp_path)
    out = tmp_path / 'out'
    calls = []
    def run(cmd, cwd, *args, **kwargs):
        calls.append(cwd)
        (Path(cwd) / 'ANSWER.txt').write_text('2')
        return 'ok'
    def fail(*args, **kwargs):
        raise OSError('simulated archive failure')
    monkeypatch.setattr(run_bench, 'run_proc', run)
    args = (slot_cfg(tmp_path), 'std', [0], 'all', str(tasks), str(out), 1)
    with monkeypatch.context() as m:
        if failure == 'move':
            m.setattr(run_bench.isolation, 'safe_archive_tree', fail)  # RT-02：归档改走安全归档器
        elif failure == 'events':
            m.setattr(run_bench, 'events_summary', fail)
        else:
            append = integrity.append_jsonl
            def fail_once(path, row, **kwargs):
                if row.get('status') == 'ok':
                    fail()
                append(path, row, **kwargs)
            m.setattr(integrity, 'append_jsonl', fail_once)
        run_bench.run_slot(*args)
    saved = list(tmp_path.rglob('ANSWER.txt'))
    assert len(saved) == 1 and saved[0].read_text() == '2'
    rec = jl(next(out.glob('attempts_*.jsonl')))[-1]
    assert rec['status'] == 'archive_error' and rec['detail']['original_status'] == 'ok'
    assert not rec['graded']
    with pytest.raises(SystemExit, match='archive_error'):
        run_bench.run_slot(*args)
    assert len(calls) == 1


def test_unavailable_accounting_tag_stops_before_dsh(tmp_path, monkeypatch):
    tasks = make_suite(tmp_path)
    out = tmp_path / 'out'
    calls = []
    def unavailable(*a, **kw):
        raise OSError('unavailable')
    monkeypatch.setattr(run_bench.LOCAL, 'open', unavailable)
    monkeypatch.setattr(run_bench.isolation, 'clean_env', lambda *args: {})
    monkeypatch.setattr(run_bench, 'run_proc', lambda *a, **k: calls.append(1) or 'ok')
    run_bench.run_slot(slot_cfg(tmp_path), 'std', [0], 'all', str(tasks), str(out), 1)
    assert not calls
    rec = jl(next(out.glob('attempts_*.jsonl')))[-1]
    assert rec['status'] == 'crash' and not rec['graded']


def test_inflight_answer_is_saved_when_another_slot_halts_new_work(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    halt = threading.Event()
    calls = []

    def in_flight(*args, **kwargs):
        calls.append(1)
        halt.set()  # 另一槽此时无法写入，不应抹掉本槽已经获得的答案
        return 'ok'

    monkeypatch.setattr(run_bench, 'run_proc', in_flight)
    out = tmp_path / 'runs'
    run_bench.run_slot(slot_cfg(tmp_path, _halt_new=halt), 'std', [0, 1], 'all', str(tasks), str(out), 1)
    assert calls == [1]
    rec, = jl(next(out.glob('attempts_*.jsonl')))
    assert rec['status'] == 'ok' and rec['rep'] == 0
    integrity.require_intact(str(out))


def test_v140_normal_exit_reaps_children(tmp_path):
    child = "import pathlib,time; pathlib.Path('ready').touch(); time.sleep(.6); pathlib.Path('late').touch()"
    parent = ("import subprocess,sys,time,pathlib\n"
              f"subprocess.Popen([sys.executable, '-c', {child!r}])\n"
              "while not pathlib.Path('ready').exists(): time.sleep(.01)\n")
    assert run_bench.run_proc([sys.executable, "-c", parent], str(tmp_path), None, 10,
                              tmp_path / "out", tmp_path / "err") == "ok"
    time.sleep(.9)
    assert (tmp_path / "ready").exists() and not (tmp_path / "late").exists()


def test_v140_launch_failure_can_resume(tmp_path, quiet_slot, monkeypatch):
    tasks = make_suite(tmp_path)
    cfg = slot_cfg(tmp_path, dsh_command=[str(tmp_path / "missing-launcher")])
    out = tmp_path / "out"
    def run():
        return run_bench.run_slot(cfg, "std", [0], "all", str(tasks), str(out), 1)
    assert run() == 1
    ledger = next(out.glob("attempts_*.jsonl"))
    assert jl(ledger)[-1]["status"] == "crash"
    monkeypatch.setattr(run_bench, "run_proc", lambda *a, **kw: "ok")
    assert run() == 1 and jl(ledger)[-1]["status"] == "ok"


def test_v140_real_javascript_workspaces_reach_launch(tmp_path, quiet_slot, monkeypatch):
    src = _fake_kit(tmp_path)
    monkeypatch.setattr(run_bench.grade, "js_cache", lambda pkg: (str(src.parent), None))
    root = Path(run_bench.ROOT) / "tasks"
    ids = {d.name for d in root.glob("code-poly-javascript-*")}
    assert len(ids) == 7
    launches = []

    def launch(cmd, cwd, *a, **kw):
        assert (Path(cwd) / "node_modules/jest/bin/jest.js").is_file()
        launches.append(cwd)
        return "ok"
    monkeypatch.setattr(run_bench, "run_proc", launch)
    try:
        run_bench.run_slot(slot_cfg(tmp_path), "std", [0], "all", str(root), str(tmp_path / "out"), 1, only=ids)
        assert len(launches) == len(ids)
        wdir = tmp_path / "new"
        wdir.mkdir()
        isolation.link_node_modules(str(wdir), str(src))
        try:
            assert any(x["term"] == "UNSAFE_LINK" for x in run_bench.preflight("solve", str(wdir), {}, [], []))
            # A link to the original grader dependencies cannot use a trusted copy's exemption.
            kit_dir, fp, _ = isolation.agent_nodekit(slot_cfg(tmp_path), str(src))
            wrong = run_bench.preflight("solve", str(wdir), {}, [], [], kit={"dir": kit_dir, "fp": fp})
            assert any(x["term"] == "UNSAFE_LINK" for x in wrong)
        finally:
            isolation.unlink_node_modules(str(wdir))
    finally:
        isolation.release_nodekits()
