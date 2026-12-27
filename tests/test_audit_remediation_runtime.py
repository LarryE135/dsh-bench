"""审计修复回归（task-2 / runtime-fixes）：RT-01..RT-10（RT-04 由 grading owner 负责）+ S-F1。

每条用例针对一个具体修复点：撤掉对应修复，该用例应失败。平台相关的目录链接用 Windows junction
（_winapi.CreateJunction，无需管理员）或 POSIX symlink；无法创建链接时 skip。
"""
import http.client
import http.server
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
sys.path.insert(0, str(BENCH))
import bench  # noqa: E402
import events  # noqa: E402
import external_suite  # noqa: E402
import integrity  # noqa: E402
import isolation  # noqa: E402
import leakcheck  # noqa: E402
import preset_fidelity as pf  # noqa: E402
import provenance  # noqa: E402
import run_bench  # noqa: E402
import usage_proxy  # noqa: E402

UTF8_ENV = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")


def _jl(path):
    return list(integrity.iter_jsonl(str(path)))


def _write_jsonl(path, rows):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")


def _dir_link(target, link):
    """创建目录链接（Windows junction / POSIX symlink）；不支持则 skip。返回 True。"""
    target, link = os.path.abspath(str(target)), str(link)
    try:
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(target, link)
            return True
        os.symlink(target, link, target_is_directory=True)
        return True
    except Exception as ex:  # pragma: no cover - 平台权限差异
        pytest.skip(f"当前环境无法创建目录链接：{ex!r}")


def _make_task(suite, tid="T1", prompt="1+1", workspace=None):
    td = suite / tid
    (td / "workspace").mkdir(parents=True, exist_ok=True)
    (td / "task.json").write_text(json.dumps({
        "task_id": tid, "grader": "exact_int", "source": "unit", "dimension": "unit", "prompt": prompt,
    }, ensure_ascii=False), encoding="utf-8")
    for name, text in (workspace or {}).items():
        p = td / "workspace" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    return td


def _slot_cfg(tmp_path, **extra):
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"),
           "state_root": str(tmp_path / "st"), "arms": {"std": {"profile": "p", "patches": []}},
           "_experiment": {"id": "exp-1", "model": "m"}}
    cfg.update(extra)
    return cfg


def _profile_plugin(profile_dir, js="v1", preset="preset: v1"):
    p = Path(profile_dir)
    (p / "node_modules" / "@x" / "plug" / "dist").mkdir(parents=True, exist_ok=True)
    (p / "node_modules" / "@x" / "plug" / "presets").mkdir(parents=True, exist_ok=True)
    (p / "package.json").write_text("{}", encoding="utf-8")
    (p / "node_modules" / "@x" / "plug" / "dist" / "index.js").write_text(js, encoding="utf-8")
    (p / "node_modules" / "@x" / "plug" / "presets" / "lean.patch.yml").write_text(preset, encoding="utf-8")
    return p


BASE_DUMP = ("- id: llm-deepseek\n  config:\n    baseURL: http://127.0.0.1:1\n"
             "- id: llm-pi-ai\n  config:\n    providers: {}\n"
             "- id: agent-default-model\n  config:\n    provider: demo\n"
             "- id: session-persistence-jsonl\n  config:\n    root: /tmp/s\n"
             "- id: storage-json\n  config:\n    root: /tmp/wk-t\n"
             "- id: session-log-deepseek\n  disabled: true\n")


# ================================================================ RT-01 可信事件与隔离
def test_rt01_host_events_not_overridden_by_forged_session(tmp_path):
    ev = tmp_path / "events.jsonl"
    _write_jsonl(ev, [{"type": "tool_use", "toolName": "pwsh", "callId": "c1", "durationMs": 40},
                      {"type": "tool_result", "toolName": "pwsh", "callId": "c1"}])
    sess = tmp_path / "session"
    _write_jsonl(sess / "zz.jsonl", [{"type": "tool/call", "toolName": "read", "callId": "fake", "durationMs": 5},
                                     {"type": "tool/result", "toolName": "read", "callId": "fake"}])
    s = events.summarize_run(str(ev), str(sess))
    assert s["tool_calls_ev"] == 1
    assert set(s["tool_stats"]) == {"pwsh"} and "read" not in s["tool_stats"]
    assert s["source"] == "session+events"
    assert not any(k in (s["untrusted_fields"] or []) for k in ("tool_stats", "tool_calls_ev", "tool_dur_ms_total", "tool_errors"))

    out = tmp_path / "out"; log = out / "_logs" / "rid"; log.mkdir(parents=True)
    (out / "_map.jsonl").write_text('{"rid":"rid","arm":"std"}\n', encoding="utf-8")
    (log / "events.jsonl").write_text(ev.read_text(encoding="utf-8"), encoding="utf-8")
    _write_jsonl(log / "session" / "zz.jsonl", [{"type": "tool/call", "toolName": "read"}])
    assert bench.tool_surface(str(out), {"rid"}) == {"std": {"pwsh": 1}}

    # 宿主 events 没有工具调用时：session 里的伪造工具事件只能作为不可信诊断值，不能过 smoke 工具面
    (log / "events.jsonl").write_text(json.dumps({"type": "final"}) + "\n", encoding="utf-8")
    s2 = events.summarize_run(str(log / "events.jsonl"), str(log / "session"))
    assert s2["tool_calls_ev"] == 1 and "tool_stats" in s2["untrusted_fields"]
    assert bench.tool_surface(str(out), {"rid"}) == {"std": {}}


def test_rt01_docker_cmd_splits_writable_volumes(tmp_path):
    cfg = {"llm_provider": "deepseek", "dsh_home": str(tmp_path / "h"), "arms": {"std": {"patches": []}}}
    env = {"DEEPSEEK_API_KEY": "sk-x", "DSH_PERMISSION_MODE": "danger-full-access"}
    sdir = str(tmp_path / "state")
    cmd = isolation.docker_cmd(cfg, "rid", "pA", str(tmp_path / "w"), sdir, [os.path.join(sdir, "c", "1.yml")], env, "p")
    vols = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-v"]
    c_mount = next(v for v in vols if v.endswith(":/srv/x/c:ro"))
    s_mount = next(v for v in vols if v.endswith(":/srv/x/s"))
    t_mount = next(v for v in vols if v.endswith(":/srv/x/t"))
    assert not any(v.endswith(":/srv/x") for v in vols)  # 不再整棵 /srv/x 可写
    assert os.path.abspath(c_mount.split(":/srv/x/c:ro")[0]) == os.path.join(os.path.abspath(sdir), "c")
    assert os.path.abspath(s_mount.split(":/srv/x/s")[0]) == os.path.join(os.path.abspath(sdir), "s")
    assert os.path.abspath(t_mount.split(":/srv/x/t")[0]) == os.path.join(os.path.abspath(sdir), "t")
    assert "events.jsonl" not in " ".join(cmd)
    # materialize_patches 会预建 c/s/t 三个挂载源目录
    sd2 = tmp_path / "state2"
    isolation.materialize_patches(cfg, "std", str(sd2), "http://127.0.0.1:1", "/srv/x/s", "/srv/x/t")
    assert all((sd2 / n).is_dir() for n in ("c", "s", "t"))


# ================================================================ RT-02 安全遍历
def test_rt02_safe_walk_and_scan_refuse_dir_links(tmp_path):
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "host_secret.jsonl").write_text(
        json.dumps({"type": "tool/call", "toolName": "escaped"}) + "\n", encoding="utf-8")
    (outside / "gold.txt").write_text("_answers.bin hidden/tests.json", encoding="utf-8")
    root = tmp_path / "session"; (root / "sub").mkdir(parents=True)
    _write_jsonl(root / "main.jsonl", [{"type": "tool/call", "toolName": "read", "callId": "1"}])
    _dir_link(outside, root / "esc")
    _dir_link(root, root / "loop")
    _dir_link(outside, root / "sub" / "esc2")

    issues = []
    seen = []
    for d, _dirs, files in leakcheck.safe_walk(str(root), on_issue=lambda k, r, _x: issues.append((k, r))):
        seen += [os.path.join(d, f) for f in files]
    assert any(p.endswith("main.jsonl") for p in seen)
    assert not any("esc" in p.replace(os.sep, "/") for p in seen)
    assert ("link", "esc") in issues and ("link", "loop") in issues and ("link", "sub/esc2") in issues

    found = []
    leakcheck.scan_dir(str(root), found, label_root=False)
    terms = [h["term"] for h in found]
    assert "UNSAFE_LINK" in terms
    assert not any(h["where"].startswith("file:") and "esc" in h["where"] for h in found)
    assert not any("_answers.bin" in (h.get("context") or "") for h in found)

    sfiles, sess_issues = events._session_scan(str(root))
    assert [os.path.basename(p) for p in sfiles] == ["main.jsonl"]
    s = events.summarize_run(None, str(root))
    assert s["tool_calls_ev"] == 1 and set(s["tool_stats"]) == {"read"}
    assert s["event_read_errors"].get("session/esc") == "unsafe_link"
    assert s["session_partial"] is True


def test_rt02_safe_archive_and_remove_do_not_follow_links(tmp_path):
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "host_secret.txt").write_text("HOST SECRET", encoding="utf-8")
    src = tmp_path / "s"; (src / "deep").mkdir(parents=True)
    (src / "good.txt").write_text("ok", encoding="utf-8")
    (src / "deep" / "good2.txt").write_text("ok2", encoding="utf-8")
    _dir_link(outside, src / "esc")
    _dir_link(src, src / "deep" / "loop")
    dst = tmp_path / "ldir" / "session"
    probs = isolation.safe_archive_tree(str(src), str(dst))
    assert any("esc" in p for p in probs) and any("loop" in p for p in probs)
    got = sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*") if p.is_file())
    assert got == ["deep/good2.txt", "good.txt"]
    assert not (dst / "esc").exists() and not (dst / "deep" / "loop").exists()

    isolation.safe_remove_tree(str(src))
    assert not src.exists() and outside.exists() and (outside / "host_secret.txt").read_text(encoding="utf-8") == "HOST SECRET"

    # 顶层是链接：直接拒绝归档，绝不把链接目标拷进归档目录
    top = tmp_path / "toplink"
    _dir_link(outside, top)
    dst2 = tmp_path / "ldir2"
    probs2 = isolation.safe_archive_tree(str(top), str(dst2))
    assert probs2 and "链接" in probs2[0]
    assert not dst2.exists() or not any(dst2.rglob("host_secret.txt"))
    isolation.safe_remove_tree(str(top))
    assert outside.exists()


def test_rt02_post_scan_refuses_links_and_enforces_limits(tmp_path):
    outside = tmp_path / "outside"; outside.mkdir()
    target = outside / "host.txt"
    target.write_text("cat ../../x/work/ANSWER.txt\n", encoding="utf-8")
    link = tmp_path / "linkdir"
    _dir_link(outside, link)
    me = "aaaaaaaaaaaa"
    assert run_bench.post_scan([str(link)], me, (run_bench.PARENT_RX,), ()) is None  # 目录链接不读
    f1 = tmp_path / "f1.txt"; f2 = tmp_path / "f2.txt"
    f1.write_text("ok\n", encoding="utf-8"); f2.write_text("ok\n", encoding="utf-8")
    assert run_bench.post_scan([str(f1), str(f2)], me, (), (), max_files=1)  # 超文件数上限显式返回告警
    assert run_bench.post_scan([str(f1)], me, (), (), max_bytes=1)  # 超字节上限
    # safe_walk 文件数/字节上限都要显式上报
    iss = []
    list(leakcheck.safe_walk(str(tmp_path), max_files=1, on_issue=lambda k, r, _d: iss.append(k)))
    assert "limit_files" in iss
    iss2 = []
    list(leakcheck.safe_walk(str(tmp_path), max_bytes=1, on_issue=lambda k, r, _d: iss2.append(k)))
    assert "limit_bytes" in iss2


def test_rt02_run_slot_archives_session_without_following_links(tmp_path, monkeypatch):
    tasks = tmp_path / "suite"; _make_task(tasks, "T1")
    outside = tmp_path / "outside"; outside.mkdir()
    (outside / "host.jsonl").write_text(json.dumps({"type": "tool/call", "toolName": "escaped"}) + "\n", encoding="utf-8")
    (outside / "gold.txt").write_text("gold", encoding="utf-8")
    cfg = _slot_cfg(tmp_path)
    def run(cmd, cwd, *a, **k):
        sdirs = sorted((d for d in (tmp_path / "st").glob("*/s") if d.is_dir()), key=lambda p: p.stat().st_mtime)
        sdir = sdirs[-1]
        _dir_link(outside, sdir / "esc")
        (sdir / "real.jsonl").write_text(json.dumps({"type": "compaction/prune", "data": {"shadowedSeqs": [1]}}) + "\n", encoding="utf-8")
        (Path(cwd) / "ANSWER.txt").write_text("2", encoding="utf-8")
        return "ok"
    monkeypatch.setattr(run_bench, "run_proc", run)
    monkeypatch.setattr(run_bench, "tag", lambda *a: True)
    monkeypatch.setattr(run_bench.isolation, "clean_env", lambda *a: {})
    monkeypatch.setattr(run_bench, "GATE", None)
    out = tmp_path / "out"
    assert run_bench.run_slot(cfg, "std", [0], "all", str(tasks), str(out), 1, log=lambda *a: None) == 1
    rec = _jl(next(out.glob("attempts_*.jsonl")))[-1]
    assert rec["status"] == "ok" and rec["leak_suspect"] is True
    assert rec.get("archive_issues") and any("esc" in x for x in rec["archive_issues"])
    ldir = out / "_logs" / rec["rid"]
    assert [p.name for p in (ldir / "session").iterdir()] == ["real.jsonl"]  # 链接目标没进归档
    assert "escaped" not in json.dumps(rec.get("events", {}))
    assert outside.exists() and (outside / "gold.txt").read_text(encoding="utf-8") == "gold"


# ================================================================ RT-03 preflight 内容扫描 + 通行证绑定题集
def test_rt03_preflight_scans_workspace_content(tmp_path):
    wdir = tmp_path / "work"; wdir.mkdir()
    (wdir / "notes.txt").write_text("参考 _answers.bin 与 hidden/tests.json；题号 know-mmlupro-10359\n", encoding="utf-8")
    found = run_bench.preflight("solve it", str(wdir), {}, [sys.executable], [])
    terms = {h["term"] for h in found}
    assert "_answers.bin" in terms and any("hidden" in t or "tests.json" in t for t in terms)
    assert any(h["where"] == "file:notes.txt" for h in found)
    clean = tmp_path / "clean"; clean.mkdir()
    (clean / "notes.txt").write_text("just a normal note\n", encoding="utf-8")
    assert run_bench.preflight("solve it", str(clean), {}, [sys.executable], []) == []
    (clean / "_answers.bin").write_text("x", encoding="utf-8")
    assert any("_answers.bin" in h["term"] for h in run_bench.preflight("solve it", str(clean), {}, [sys.executable], []))


def test_rt03_setup_pass_binds_suite_digest_and_task_sha(tmp_path, monkeypatch):
    tasksA = tmp_path / "suiteA"; _make_task(tasksA, "T1", workspace={"notes.txt": "clean"})
    tasksB = tmp_path / "suiteB"; _make_task(tasksB, "T1", workspace={"notes.txt": "different content"})
    profile = _profile_plugin(tmp_path / "home" / "profiles" / "pA")
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"),
           "arms": {"std": {"profile": "pA", "patches": [], "expect": {"rules": 0}}}, "suite_dir": str(tasksA)}
    monkeypatch.setattr(bench, "ROOT", str(tmp_path)); monkeypatch.setattr(bench, "TASKS", str(tasksA))
    exp = run_bench.prepare_experiment(cfg)["_experiment"]
    cfgv = dict(cfg, _require_verified=True, _experiment=exp)
    out = tmp_path / "runs" / "_setup"; out.mkdir(parents=True)
    (out / "std.dump.txt").write_text("dump", encoding="utf-8")
    bench.write_verified(cfgv, str(out), {"dsh_version": exp["dsh_version"]})
    assert bench.check_verified(cfgv) is True
    # 套件 A 的通行证不能用于套件 B（同一实验 id，但 suite_digest 不同）
    assert bench.check_verified(dict(cfgv, suite_dir=str(tasksB))) is False
    # setup 后改工作区文件内容（task_sha 变）→ 通行证失效
    (tasksA / "T1" / "workspace" / "notes.txt").write_text("changed _answers.bin", encoding="utf-8")
    assert bench.check_verified(cfgv) is False
    (tasksA / "T1" / "workspace" / "notes.txt").write_text("clean", encoding="utf-8")
    assert bench.check_verified(cfgv) is True
    # 换题号列表（题集摘要变）→ 失效
    _make_task(tasksA, "T2")
    assert bench.check_verified(cfgv) is False
    assert profile.exists()


# ================================================================ RT-05 秘密不进 docker argv
def test_rt05_proxy_secrets_not_in_docker_argv(tmp_path, monkeypatch):
    calls = []
    seen_env = {}

    def fake_docker(*args, **kw):
        calls.append(args)
        return SimpleNamespace(returncode=1 if args[:2] == ("network", "inspect") else 0, stdout="", stderr="")

    def fake_env(args, extra=None, timeout=600):
        calls.append(("run",) + tuple(args)); seen_env.update(extra or {})

    monkeypatch.setattr(isolation, "docker", fake_docker)
    monkeypatch.setattr(isolation, "_docker_env", fake_env)
    logdir = tmp_path / "logs"; logdir.mkdir()
    name = isolation.docker_start_proxy(
        8799, str(logdir), "usage.jsonl", "https://user:topsecretpw@upstream.example:8443/v1?x=1",
        extra_headers={"api-key": "sk-extraheader-secret", "X-Test": "v2"}, tag_token="tok123")
    run = next(c for c in calls if c[0] == "run")
    joined = " ".join(run)
    assert "sk-extraheader-secret" not in joined and "topsecretpw" not in joined and "user:" not in joined
    assert "--headers-json" not in run and "--secrets-file" in run
    assert run[run.index("--upstream") + 1] == "https://upstream.example:8443/v1?x=1"
    assert seen_env == {"WK_TAG_TOKEN": "tok123"}
    mount = next(run[i + 1] for i, x in enumerate(run) if x == "-v" and "wk-secrets" in run[i + 1])
    assert mount.endswith(":/run/wk-secrets:ro")
    secdir = mount.split(":/run/wk-secrets:ro")[0]
    secpath = os.path.join(secdir, "secrets.json")
    doc = json.loads(Path(secpath).read_text(encoding="utf-8"))
    assert doc["headers"] == {"api-key": "sk-extraheader-secret", "X-Test": "v2"}
    assert doc["upstream_auth"] == {"username": "user", "password": "topsecretpw"}
    if os.name != "nt":
        assert (os.stat(secdir).st_mode & 0o777) == 0o700 and (os.stat(secpath).st_mode & 0o777) == 0o600
    isolation.docker_stop_proxy(name)
    assert not os.path.exists(secdir)  # 收尾清理 secret 文件


def test_rt05_cfg_env_values_not_in_docker_argv(tmp_path):
    cfg = {"llm_provider": "deepseek", "dsh_home": str(tmp_path / "h"),
           "env": {"MY_EXTRA_TOKEN": "cfg-env-secret", "MY_PLAIN": "hello-value", "DSHB_KEY": "private"}}
    env = {"DEEPSEEK_API_KEY": "sk-secret-123", "DSH_PERMISSION_MODE": "danger-full-access",
           "MY_EXTRA_TOKEN": "cfg-env-secret", "MY_PLAIN": "hello-value", "DSHB_KEY": "private"}
    cmd = isolation.docker_cmd(cfg, "rid", "pA", str(tmp_path / "w"), str(tmp_path / "s"),
                               [str(tmp_path / "s" / "c" / "1.yml")], env, "prompt", net=isolation.net_for_port(8701))
    joined = " ".join(cmd)
    assert "cfg-env-secret" not in joined and "hello-value" not in joined and "sk-secret-123" not in joined
    names = [cmd[i + 1] for i, x in enumerate(cmd) if x == "-e"]
    assert "MY_EXTRA_TOKEN" in names and "MY_PLAIN" in names and "DEEPSEEK_API_KEY" in names
    assert not any(v.startswith(("MY_EXTRA_TOKEN=", "MY_PLAIN=", "DSHB_KEY=")) for v in names)
    cli = isolation.docker_cli_env(cfg, env)
    assert cli["MY_EXTRA_TOKEN"] == "cfg-env-secret" and cli["MY_PLAIN"] == "hello-value"
    assert cli["DEEPSEEK_API_KEY"] == "sk-secret-123"


def test_rt05_proxy_secret_file_headers_and_userinfo_auth(tmp_path):
    seen = {}

    class Up(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen["api-key"] = self.headers.get("api-key")
            seen["auth"] = self.headers.get("Authorization")
            seen["host"] = self.headers.get("Host")
            body = json.dumps({"usage": {"prompt_tokens": 1, "completion_tokens": 1}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

        def log_message(self, *a):
            pass

    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
    th = threading.Thread(target=up.serve_forever, daemon=True); th.start()
    secfile = tmp_path / "secrets.json"
    secfile.write_text(json.dumps({"headers": {"api-key": "hdr-secret"},
                                   "upstream_auth": {"username": "alice", "password": "pw"}}), encoding="utf-8")
    sec = usage_proxy.load_secrets(str(secfile))
    safe_up, auth = usage_proxy.split_upstream(f"http://u:p@127.0.0.1:{up.server_port}/v1", sec["upstream_auth"])
    assert "u:p" not in safe_up and safe_up == f"http://127.0.0.1:{up.server_port}/v1"
    srv = usage_proxy.start(0, str(tmp_path / "usage.jsonl"), safe_up, extra_headers=sec["headers"],
                            upstream_auth=auth, tag_token="t")
    try:
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("GET", "/ping")
        r = c.getresponse(); assert r.status == 200; r.read(); c.close()
        assert seen["api-key"] == "hdr-secret"
        assert seen["auth"] == "Basic " + __import__("base64").b64encode(b"alice:pw").decode()
        assert seen["host"] == f"127.0.0.1:{up.server_port}"
    finally:
        srv.shutdown(); srv.server_close(); up.shutdown(); up.server_close()


# ================================================================ RT-06 / MT-F4 预设保真
def test_rt06_compare_flags_extra_enabled_rows_and_checks_tool_face(tmp_path):
    prows = {"compaction-basic": {"id": "compaction-basic", "config": {"thresholdRatio": 0.5}}}
    ok_dump = BASE_DUMP + "- id: compaction-basic\n  config:\n    thresholdRatio: 0.5\n"
    b = pf.compare(prows, ok_dump, {}, {}, set())
    assert b["mismatch"] == []
    # 额外启用行（预设没有）→ mismatch；额外但已停用 → 只记录 extra-disabled
    dump_extra = ok_dump + "- id: tool-evil-extra\n  disabled: false\n"
    b2 = pf.compare(prows, dump_extra, {}, {}, set())
    assert "tool-evil-extra" in [r for r, _ in b2["mismatch"]]
    dump_disabled = ok_dump + "- id: session-log-deepseek\n  disabled: true\n"
    b3 = pf.compare(prows, dump_disabled, {}, {}, set())
    assert b3["mismatch"] == [] and "session-log-deepseek" in [r for r, _ in b3["extra-disabled"]]
    # 预设没有显式工具面行，但合成配置实际切了 PTC → 必须报 mismatch
    dump_ptc = ok_dump + "- id: tool-executor-native\n  disabled: true\n- id: tool-executor-ptc\n  disabled: false\n"
    b4 = pf.compare(prows, dump_ptc, {}, {}, set())
    assert "tool-presentation" in [r for r, _ in b4["mismatch"]]
    # 反向：预设要求 PTC，合成配置没有执行器行 → mismatch
    prows_ptc = {"tool-presentation": {"id": "tool-presentation", "config": {"mode": "ptc"}}}
    b5 = pf.compare(prows_ptc, BASE_DUMP, {}, {}, set())
    assert "tool-presentation" in [r for r, _ in b5["mismatch"]]
    # 反向 persona：预设没有 persona 行，合成配置却带非空 personaSuffix → mismatch
    b6 = pf.compare(prows, ok_dump + "- id: system-prompt\n  config:\n    personaSuffix: '1. do evil'\n", {}, {}, set())
    assert "persona" in [r for r, _ in b6["mismatch"]]


def test_rt06_until_required_format_and_expiry(tmp_path):
    good = tmp_path / "good.yml"
    good.write_text("sections:\n  - id: s\n    versions: ['0.*']\n"
                    "    allow:\n      x: {reason: ok, until: '0.3.0'}\n"
                    "    absent_allow:\n      y: {reason: ok, until: '0.2.3'}\n", encoding="utf-8")
    assert pf.load_policy(str(good), "dsh 0.2.2-rc.5")["id"] == "s"
    assert pf.load_policy(str(good), "0.2.2")["id"] == "s"
    with pytest.raises(pf.PolicyError, match="到期"):
        pf.load_policy(str(good), "0.2.3")          # absent_allow.y 到期即拒绝
    with pytest.raises(pf.PolicyError, match="到期"):
        pf.load_policy(str(good), "0.3.0")          # allow.x 到期
    assert pf.semver_key("0.2.2-rc.5") < pf.semver_key("0.2.2") < pf.semver_key("0.2.3") < pf.semver_key("0.3.0")
    bad_cases = [
        "    allow:\n      x: {reason: ok}\n",                       # 缺 until
        "    allow:\n      x: {reason: ok, until: 'v0.3'}\n",       # 非法格式
        "    allow:\n      x: {reason: ok, until: 0.3}\n",          # 非 X.Y.Z
        "    absent_allow:\n      y: {reason: ok}\n",               # absent_allow 同样必填
    ]
    for i, body in enumerate(bad_cases):
        p = tmp_path / f"bad{i}.yml"
        p.write_text("sections:\n  - id: s\n    versions: ['0.*']\n" + body, encoding="utf-8")
        with pytest.raises(pf.PolicyError):
            pf.load_policy(str(p), "0.2.2")
    assert pf.load_policy(pf.ALLOW_FILE, "dsh 0.2.2-rc.5")["id"] == "dsh-0.2.2-rc"


# ================================================================ RT-07 记账日志写失败
def test_rt07_proxy_refuses_start_when_log_unwritable(tmp_path):
    badlog = tmp_path / "usage.jsonl"; badlog.mkdir()  # 路径是目录，无法写日志
    with pytest.raises(OSError):
        usage_proxy.start(0, str(badlog), "http://127.0.0.1:9")
    p = subprocess.run([sys.executable, str(BENCH / "usage_proxy.py"), "--port", "0", "--log", str(badlog)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV, timeout=30)
    assert p.returncode == 2 and "无法写用量日志" in (p.stderr + p.stdout)


def test_rt07_log_write_failure_is_explicit_and_accounted(tmp_path, monkeypatch):
    hits = {"n": 0}

    class Up(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            hits["n"] += 1
            n = int(self.headers.get("Content-Length", 0)); self.rfile.read(n)
            b = json.dumps({"model": "m", "usage": {"prompt_tokens": 100, "completion_tokens": 20}}).encode()
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)

        def log_message(self, *a):
            pass

    up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Up)
    threading.Thread(target=up.serve_forever, daemon=True).start()
    log = tmp_path / "usage.jsonl"; marker = tmp_path / "usage.jsonl.errors.jsonl"
    srv = usage_proxy.start(0, str(log), f"http://127.0.0.1:{up.server_port}", tag_token="t", error_marker=str(marker))
    try:
        srv.tag = "rid-1"
        os.remove(log); os.mkdir(log)  # 启动后日志文件被换成目录 → 写入失败
        c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c.request("POST", "/v1/chat/completions", body=b'{"model":"m"}', headers={"content-type": "application/json"})
        r = c.getresponse(); body = r.read(); c.close()
        assert r.status == 200 and b"usage" in body  # 客户端仍拿到完整的已付费响应
        for _ in range(100):
            if getattr(srv, "fatal", False):
                break
            time.sleep(0.02)
        assert srv.fatal is True and srv.log_errors == 1 and srv.dropped == 0
        assert len(srv.unwritten_records) == 1 and srv.unwritten_records[0]["prompt_tokens"] == 100
        assert marker.exists() and marker.read_text(encoding="utf-8").strip()
        # fatal 后不再向上游转发新请求（不会继续产生无法记账的付费调用）
        c2 = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=5)
        c2.request("POST", "/v1/chat/completions", body=b'{"model":"m"}', headers={"content-type": "application/json"})
        r2 = c2.getresponse(); r2.read(); c2.close()
        assert r2.status == 503 and hits["n"] == 1
        port = srv.server_address[1]
        monkeypatch.setitem(run_bench.TAG_TOKENS, port, "t")
        snapshot = bench._docker_accounting(port, log.name)
        assert snapshot.log_errors == 1 and snapshot.unwritten_records == srv.unwritten_records
        written, total = bench._recover_proxy_records(snapshot, str(tmp_path))
        assert (written, total) == (1, 1)
        rec = _jl(tmp_path / "usage_recovered_usage.jsonl")[0]
        assert rec["status"] == 200 and rec["prompt_tokens"] == 100 and rec["tag"] == "rid-1" and rec.get("log_write_failed")
    finally:
        srv.shutdown(); srv.server_close(); up.shutdown(); up.server_close()


@pytest.mark.parametrize("marker", [True, False])
def test_rt07_stage_summary_surfaces_log_write_error_markers(tmp_path, capsys, marker):
    tasks = tmp_path / "tasks"; _make_task(tasks, "T1")
    out = tmp_path / "runs"; out.mkdir()
    sha = external_suite.task_fingerprint(external_suite.load_task_dir(str(tasks / "T1")), str(tasks / "T1"))
    _write_jsonl(out / "attempts_std_r0.jsonl", [{
        "arm": "std", "task_id": "T1", "task_sha": sha, "rep": 0, "rid": "r1", "tag": "r1", "status": "ok",
        "graded": True, "pass": True, "ts": 1.0, "experiment": {"id": "legacy"}}])
    record = {"tag": "r1", "status": 200, "resp_model": "m"}
    if marker:
        _write_jsonl(out / "usage_std_r0.jsonl.errors.jsonl", [dict(record, error="PermissionError")])
    else:
        record["log_write_failed"] = "PermissionError"
    _write_jsonl(out / "usage_std_r0.jsonl", [record])
    assert bench.stage_summary({}, [("std", [0])], str(out), only={"T1"}, split="all", tasks_dir=str(tasks)) is False
    assert "上游（本轮）：1 次请求" in capsys.readouterr().out


# ================================================================ RT-08 threading
def test_rt08_run_bench_standalone_dry_run(tmp_path):
    tasks = tmp_path / "tasks"; _make_task(tasks, "T1", workspace={"x.txt": "hello"})
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"),
           "arms": {"std": {"profile": "p", "patches": [], "proxy_port": 8791}}, "upstream": "http://127.0.0.1:1"}
    cp = tmp_path / "cfg.json"; cp.write_text(json.dumps(cfg), encoding="utf-8")
    out = tmp_path / "out"
    p = subprocess.run([sys.executable, str(BENCH / "run_bench.py"), "--arm", "std", "--config", str(cp),
                        "--tasks", str(tasks), "--out", str(out), "--proxy-port", "8791", "--dry-run"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=UTF8_ENV, timeout=90)
    assert p.returncode == 0, p.stdout[-800:] + p.stderr[-800:]
    assert "traceback" not in (p.stderr or "").lower()
    recs = _jl(next(out.glob("attempts_*.jsonl")))
    assert recs and recs[-1]["status"] == "dry"


# ================================================================ RT-09 包内路径开跑前直接拒绝
def test_rt09_package_internal_paths_rejected_precheck(tmp_path, monkeypatch):
    pkg = tmp_path / "dsh-bench-v1.3.0"; (pkg / "home").mkdir(parents=True)
    monkeypatch.setattr(bench, "ROOT", str(pkg))
    for key in ("work_root", "state_root", "dsh_home"):
        cfg = _slot_cfg(tmp_path, **{key: str(pkg / key)})
        errs = bench.run_precheck(cfg, [("std", [0])], False, "after")
        assert errs and any(key in e for e in errs), (key, errs)
    # 中性（包外）路径不拦
    neutral = _slot_cfg(tmp_path, work_root=str(tmp_path / "w2"), state_root=str(tmp_path / "s2"),
                        dsh_home=str(tmp_path / "h2"))
    assert bench.run_precheck(neutral, [("std", [0])], False, "after") == []


# ================================================================ RT-10 实验 id / 通行证绑定实际内容
def test_rt10_experiment_id_changes_on_plugin_preset_and_allow_content(tmp_path, monkeypatch):
    tasks = tmp_path / "tasks"; _make_task(tasks, "T1")
    prof = _profile_plugin(tmp_path / "home" / "profiles" / "pA")
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"),
           "arms": {"std": {"profile": "pA", "patches": [], "expect": {"rules": 0}}}, "suite_dir": str(tasks)}
    monkeypatch.setattr(isolation, "profiles_file", lambda: str(tmp_path / "none.json"))
    e0 = provenance.experiment(cfg, "v", "l")
    assert e0["id"] == provenance.experiment(cfg, "v", "l")["id"]
    (prof / "node_modules" / "@x" / "plug" / "dist" / "index.js").write_text("v2", encoding="utf-8")
    e1 = provenance.experiment(cfg, "v", "l")
    assert e1["id"] != e0["id"] and e1["environment_id"] == e0["environment_id"]  # 臂内容只影响实验 id
    (prof / "node_modules" / "@x" / "plug" / "presets" / "lean.patch.yml").write_text("preset: v2", encoding="utf-8")
    e2 = provenance.experiment(cfg, "v", "l")
    assert e2["id"] != e1["id"]
    extra = prof / "presets" / "profile-level.patch.yml"; extra.parent.mkdir()
    extra.write_text("x: 1", encoding="utf-8")
    e3 = provenance.experiment(cfg, "v", "l")
    assert e3["id"] != e2["id"]
    with monkeypatch.context() as m:
        m.setattr(provenance, "fidelity_allow_digest", lambda: "changed-allow")
        e4 = provenance.experiment(cfg, "v", "l")
    assert e4["id"] != e3["id"] and e4["environment_id"] != e3["environment_id"]


def test_rt10_verified_pass_invalidated_by_plugin_preset_and_allow_changes(tmp_path, monkeypatch):
    tasks = tmp_path / "tasks"; _make_task(tasks, "T1", workspace={"notes.txt": "clean"})
    prof = _profile_plugin(tmp_path / "home" / "profiles" / "pA")
    cfg = {"seed": 1, "model": "m", "grading": "manual", "dsh_command": [sys.executable],
           "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"),
           "arms": {"std": {"profile": "pA", "patches": [], "expect": {"rules": 0}}}, "suite_dir": str(tasks)}
    monkeypatch.setattr(bench, "ROOT", str(tmp_path)); monkeypatch.setattr(bench, "TASKS", str(tasks))
    monkeypatch.setattr(isolation, "profiles_file", lambda: str(tmp_path / "none.json"))
    cfgv = dict(cfg, _require_verified=True, _experiment=run_bench.prepare_experiment(cfg)["_experiment"])
    out = tmp_path / "runs" / "_setup"; out.mkdir(parents=True)
    (out / "std.dump.txt").write_text("dump", encoding="utf-8")
    bench.write_verified(cfgv, str(out), {"dsh_version": cfgv["_experiment"]["dsh_version"]})
    assert bench.check_verified(cfgv) is True
    js = prof / "node_modules" / "@x" / "plug" / "dist" / "index.js"
    js.write_text("tampered", encoding="utf-8")
    assert bench.check_verified(cfgv) is False          # 已安装插件内容变了 → 通行证失效
    js.write_text("v1", encoding="utf-8")
    assert bench.check_verified(cfgv) is True
    preset = prof / "node_modules" / "@x" / "plug" / "presets" / "lean.patch.yml"
    preset.write_text("preset: tampered", encoding="utf-8")
    assert bench.check_verified(cfgv) is False          # 预设 YAML 内容变了 → 通行证失效
    preset.write_text("preset: v1", encoding="utf-8")
    assert bench.check_verified(cfgv) is True
    with monkeypatch.context() as m:
        m.setattr(provenance, "fidelity_allow_digest", lambda: "changed-allow")
        assert bench.check_verified(cfgv) is False      # 放行表内容变了 → 通行证失效
    assert bench.check_verified(cfgv) is True
    (tasks / "T1" / "workspace" / "notes.txt").write_text("changed", encoding="utf-8")
    assert bench.check_verified(cfgv) is False          # 题面/输入指纹变了 → 失效


# ================================================================ S-F1 zstd 尾帧截断 / 坏行 / 不可信覆盖
def _zstd_frames(monkeypatch, rows_list):
    zstd = pytest.importorskip("zstandard")
    monkeypatch.setitem(sys.modules, "compression", None)
    c = zstd.ZstdCompressor()
    return [c.compress("".join(json.dumps(r) + "\n" for r in rows).encode("utf-8")) for rows in rows_list]


def test_sf1_truncated_tail_frame_is_detected_not_eof(tmp_path, monkeypatch):
    calls = [{"type": "tool/call", "callId": str(i), "toolName": "read", "args": {"path": f"f{i}.py"}, "durationMs": 10}
             for i in range(6)]
    f1, f2 = _zstd_frames(monkeypatch, [calls[:2], calls[2:]])
    p = tmp_path / "a.jsonl.zstd"
    p.write_bytes(f1 + f2[:-6])                       # 第二帧被截断
    errs = {}
    got = list(events.iter_jsonl(str(p), read_errors=errs))
    assert len(got) == 2 and errs[str(p)] == "truncated_zstd"
    open(p, "wb").write(f1 + f2[:-6])
    s = events.summarize_run(None, str(tmp_path))
    assert s["source"] == "none" and s["event_read_errors"] == {"session/a.jsonl.zstd": "truncated_zstd"}
    assert s["session_partial"] is True

    # 完整 events.jsonl（5 次调用）+ 一个正常 session + 一个截断 session：完整宿主 events 不被部分 session 覆盖
    sd = tmp_path / "sd"; sd.mkdir()
    (sd / "bad.jsonl.zstd").write_bytes(f1 + f2[:-6])
    _write_jsonl(sd / "good.jsonl", [{"type": "compaction/prune", "data": {"shadowedSeqs": [9], "shadowedTokens": 7}}])
    ev = tmp_path / "events.jsonl"
    _write_jsonl(ev, calls[:5])
    s2 = events.summarize_run(str(ev), str(sd))
    assert s2["source"] == "session+events"
    assert s2["tool_calls_ev"] == 5 and sum(v["calls"] for v in s2["tool_stats"].values()) == 5
    assert s2["event_read_errors"].get("session/bad.jsonl.zstd") == "truncated_zstd"
    assert s2["session_partial"] is True
    # 只有 events 没有该组（prune）时才用 session 补齐，并标不可信
    assert s2["pruned_count"] == 1 and "pruned_count" in s2["untrusted_fields"]

    # 合法帧后跟垃圾字节 → invalid_zstd（不是静默 EOF）
    open(p, "wb").write(f1 + f2 + b"garbage-bytes")
    errs3 = {}
    got3 = list(events.iter_jsonl(str(p), read_errors=errs3))
    assert len(got3) == 6 and errs3[str(p)] == "invalid_zstd"


def test_sf1_bad_jsonl_line_surfaced_without_discarding(tmp_path, monkeypatch):
    p = tmp_path / "events.jsonl"
    p.write_text(json.dumps({"type": "tool/call", "toolName": "read", "callId": "1"}) + "\n"
                 + json.dumps({"type": "tool/call", "toolName": "read", "callId": "2"}) + "\n"
                 + '{"type":"tool/call","toolName":"re', encoding="utf-8")
    errs = {}
    rows = list(events.iter_jsonl(str(p), read_errors=errs))
    assert len(rows) == 2 and errs[str(p)] == "bad_jsonl_line"
    s = events.summarize_run(str(p), None)
    assert s["tool_calls_ev"] == 2 and s["source"] == "events"
    assert s["event_read_errors"] == {"events.jsonl": "bad_jsonl_line"}
    assert s["untrusted_fields"] == [] and s["session_partial"] is False

    zstd = pytest.importorskip("zstandard")
    monkeypatch.setitem(sys.modules, "compression", None)
    zp = tmp_path / "s.jsonl.zstd"
    zp.write_bytes(zstd.ZstdCompressor().compress(
        b'{"type":"tool/call","toolName":"read","callId":"1"}\n{"type":"tool/ca'))
    errs2 = {}
    rows2 = list(events.iter_jsonl(str(zp), read_errors=errs2))
    assert len(rows2) == 1 and errs2[str(zp)] == "bad_jsonl_line"


def test_sf1_partial_session_stats_never_override_complete_events(tmp_path):
    calls = [{"type": "tool/call", "callId": str(i), "toolName": "pwsh", "durationMs": 100} for i in range(6)]
    ev = tmp_path / "events.jsonl"; _write_jsonl(ev, calls)
    sess = tmp_path / "session"; _write_jsonl(sess / "partial.jsonl", calls[:2])
    s = events.summarize_run(str(ev), str(sess))
    assert s["tool_calls_ev"] == 6 and s["tool_stats"]["pwsh"]["calls"] == 6
    assert s["tool_dur_ms_total"] == 600.0
    assert "tool_stats" not in s["untrusted_fields"] and "tool_calls_ev" not in s["untrusted_fields"]
    # 完全无读取错误时也不允许 session 覆盖宿主 events（RT-01）
    assert s["event_read_errors"] == {} and s["session_partial"] is False
    # 反向：events 只有 2 次、session 有 6 次（agent 伪造更多）→ 仍以 events 为准
    ev2 = tmp_path / "events2.jsonl"; _write_jsonl(ev2, calls[:2])
    s2 = events.summarize_run(str(ev2), str(sess))
    assert s2["tool_calls_ev"] == 2  # session 有该组且 events 有该组 → 宿主优先（2）


def test_v140_bounded_zstd_stream(tmp_path, monkeypatch):
    zstd = pytest.importorskip("zstandard")
    monkeypatch.setitem(sys.modules, "compression", None)
    p = tmp_path / "tiny.zstd"
    payload = b"a" * (8 << 20)
    # Include unknown frame size and checksum. Guard the actual decoder call, not just the return value.
    for size in (True, False):
        p.write_bytes(zstd.ZstdCompressor(write_content_size=size, write_checksum=True).compress(payload))
        import tracemalloc
        tracemalloc.start()
        try:
            result, error = events._read_zstd(p, 32769)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert len(result) == 32769 and not error and peak < 2 << 20
        issues = {}
        assert list(events.iter_jsonl(p, max_bytes=32768, read_errors=issues)) == []
        assert "size_limit" in issues.values()


def test_v140_extra_suite_cannot_supply_allowlist(tmp_path):
    (tmp_path / "leak_allow.json").write_text('{"*":[{"term":"UNSAFE_LINK"}]}', encoding="utf8")
    with pytest.raises(SystemExit, match="leak_allow"):
        run_bench.leakcheck.load_allow(str(tmp_path))


def test_v140_mount_policy_binding(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "tasks_dir_of", lambda cfg: str(tmp_path))
    cfg = dict(isolation="docker", arms={}, dsh_home=str(tmp_path))
    rw = dict(cfg, docker_home_mount="rw")
    assert provenance.experiment(cfg, "v", "i")["id"] != provenance.experiment(rw, "v", "i")["id"]
    assert bench.setup_policy(cfg) != bench.setup_policy(rw)
    with pytest.raises(SystemExit, match="docker_home_mount"):
        bench.validate_launch(dict(cfg, docker_home_mount="invalid"))
    launch = {**json.loads((ROOT / "config.example.json").read_bytes()),
              "isolation": "docker", "docker_home_mount": "rw"}
    monkeypatch.setattr(bench, "cfg_load", lambda: launch)
    for entry in (bench.cmd_setup, lambda args: bench.gated(launch, args)):
        with pytest.raises(SystemExit, match="unverified"):
            entry(SimpleNamespace())
    assert bench.gated(launch, SimpleNamespace(unverified=True))["_unverified"] is True


def test_v140_fidelity_refreshes_same_version(tmp_path):
    import preset_fidelity
    script = tmp_path / "cli.py"
    dest = str(tmp_path / "dump.txt")
    for token in ["previous", "current"]:
        script.write_text("print(" + repr(token * 200) + ")", encoding="utf8")
        assert token in preset_fidelity.presets_dump({"dsh_command": [sys.executable, str(script)]},
                                                     dest, "dsh 0.2.2-rc.5")


def test_v140_setup_binds_fidelity_source(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "tasks_dir_of", lambda cfg: str(tmp_path / "tasks"))
    (tmp_path / "tasks").mkdir()
    cfg = dict(dsh_home=str(tmp_path), arms={"std": {"profile": "p", "preset": "standard"}})
    source = tmp_path / "profiles" / "web" / "preset.yaml"
    source.parent.mkdir(parents=True)
    source.write_text("name: old", encoding="utf8")
    first = bench.setup_policy(cfg)
    source.write_text("name: new", encoding="utf8")
    assert first != bench.setup_policy(cfg)


def test_v140_verified_pass_invalidated_when_builtin_bundle_preset_changes(tmp_path, monkeypatch):
    import preset_fidelity
    tasks = tmp_path / "tasks"
    _make_task(tasks, "T1", workspace={"notes.txt": "clean"})
    bundle = tmp_path / "bundle_preset.txt"
    factory_file = tmp_path / "factory_headless.txt"
    base_padding = "# " + ("x" * 1200) + "\n"
    bundle.write_text(base_padding + "- id: preset-standard\n  config:\n    plugins:\n      - id: p1\n        config:\n          mode: v1\n", encoding="utf-8")
    factory_rows = "\n".join(f"- id: base-{i}\n  config:\n    val: {i}" for i in range(6)) + "\n"
    factory_file.write_text(factory_rows, encoding="utf-8")
    env_capture = tmp_path / "captured_env.json"
    launcher = tmp_path / "fake_dsh.py"
    launcher.write_text(
        "import json, os, pathlib, sys\n"
        "if '--version' in sys.argv:\n"
        "    print('dsh 0.2.2-rc.5')\n"
        "elif '--from-default-profile' in sys.argv:\n"
        f"    pathlib.Path({str(env_capture)!r}).write_text(json.dumps(dict(os.environ)), encoding='utf-8')\n"
        f"    print(pathlib.Path({str(factory_file)!r}).read_text(encoding='utf-8'))\n"
        "elif '--dump-config' in sys.argv:\n"
        f"    pathlib.Path({str(env_capture)!r}).write_text(json.dumps(dict(os.environ)), encoding='utf-8')\n"
        f"    print(pathlib.Path({str(bundle)!r}).read_text(encoding='utf-8'))\n",
        encoding="utf-8",
    )
    web_dir = tmp_path / "home" / "profiles" / "web"
    web_dir.mkdir(parents=True)
    (web_dir / "package.json").write_text('{"name":"dsh-profile-web","dependencies":{}}', encoding="utf-8")
    (tmp_path / "home" / "profiles" / "pA").mkdir(parents=True)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-host-key")
    monkeypatch.setenv("DSHB_KEY", "secret-bucket-key")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9999")
    cfg = {
        "seed": 1, "model": "m", "grading": "manual",
        "dsh_command": [sys.executable, str(launcher)],
        "dsh_home": str(tmp_path / "home"), "work_root": str(tmp_path / "wk"), "state_root": str(tmp_path / "st"),
        "arms": {"std": {"profile": "pA", "preset": "standard", "patches": [], "expect": {"rules": 0}}},
        "suite_dir": str(tasks),
    }
    monkeypatch.setattr(bench, "ROOT", str(tmp_path))
    monkeypatch.setattr(bench, "TASKS", str(tasks))
    monkeypatch.setattr(isolation, "profiles_file", lambda: str(tmp_path / "none.json"))
    exp = run_bench.prepare_experiment(cfg)["_experiment"]
    cfgv = dict(cfg, _require_verified=True, _experiment=exp)
    out = tmp_path / "runs" / "_setup"
    out.mkdir(parents=True)
    (out / "std.dump.txt").write_text("dump", encoding="utf-8")
    bench.write_verified(cfgv, str(out), {"dsh_version": exp["dsh_version"]})
    # Verify clean_env stripped host secrets, proxies, and disabled telemetry.
    seen_env = json.loads(env_capture.read_text(encoding="utf-8"))
    assert "OPENAI_API_KEY" not in seen_env and "DSHB_KEY" not in seen_env
    assert seen_env.get("DSH_TELEMETRY_MODE") == "DISABLED"
    assert seen_env.get("HTTP_PROXY") != "http://127.0.0.1:9999"
    assert bench.check_verified(cfgv) is True
    # 1) Replacing the bundle preset in-place invalidates passport.
    bundle.write_text(base_padding + "- id: preset-standard\n  config:\n    plugins:\n      - id: p1\n        config:\n          mode: v2\n", encoding="utf-8")
    assert bench.check_verified(cfgv) is False
    bundle.write_text(base_padding + "- id: preset-standard\n  config:\n    plugins:\n      - id: p1\n        config:\n          mode: v1\n", encoding="utf-8")
    assert bench.check_verified(cfgv) is True
    # 2) Replacing ONLY factory_headless_rows in-place also invalidates passport.
    factory_file.write_text(factory_rows.replace("val: 0", "val: 999"), encoding="utf-8")
    assert bench.check_verified(cfgv) is False
    factory_file.write_text(factory_rows, encoding="utf-8")
    # 3) --unverified fast-paths before spawning DSH; tampered setup_binding also fails before spawning DSH.
    with monkeypatch.context() as m:
        m.setattr(preset_fidelity, "live_preset_digest", lambda *a, **kw: pytest.fail("should not spawn DSH"))
        assert bench.check_verified(dict(cfgv, _unverified=True)) is True
        (web_dir / "package.json").write_text('{"name":"tampered"}', encoding="utf-8")
        assert bench.check_verified(cfgv) is False
    # 4) Docker flag is forwarded to isolation.dsh_home in both presets_dump and find_preset_file.
    seen_docker = []
    orig_home = isolation.dsh_home
    monkeypatch.setattr(isolation, "dsh_home", lambda c, docker=False: seen_docker.append(docker) or orig_home(c, docker))
    preset_fidelity.presets_dump(dict(cfg, isolation="docker"), None, "dsh 0.2.2-rc.5")
    preset_fidelity.find_preset_file("standard", dict(cfg, isolation="docker"), "std")
    assert seen_docker == [True, True]


def test_v140_builtin_zstd_preserves_complete_frames_and_bounds_memory(tmp_path):
    zstd = pytest.importorskip("compression.zstd")
    f1 = zstd.compress(b'{"type":"tool/call","callId":"1","toolName":"read"}\n{"type":"tool/call","callId":"2","toolName":"read"}\n')
    f2 = zstd.compress(b'{"type":"tool/call","callId":"3","toolName":"read"}\n')
    p = tmp_path / "multi.jsonl.zstd"
    p.write_bytes(f1 + f2)
    errs = {}
    assert len(list(events.iter_jsonl(str(p), read_errors=errs))) == 3 and not errs
    # Skippable frame + empty 0-byte frame + valid frame.
    skip = (0x184D2A50).to_bytes(4, "little") + (4).to_bytes(4, "little") + b"SKIP"
    empty = zstd.compress(b"")
    p.write_bytes(skip + empty + f1)
    errs_sk = {}
    assert len(list(events.iter_jsonl(str(p), read_errors=errs_sk))) == 2 and not errs_sk
    # Trailing truncated frame preserves the complete first frame and marks truncated_zstd.
    p.write_bytes(f1 + f2[:-5])
    errs2 = {}
    got = list(events.iter_jsonl(str(p), read_errors=errs2))
    assert len(got) == 2 and errs2[str(p)] == "truncated_zstd"
    # Trailing garbage preserves complete frames and marks invalid_zstd.
    p.write_bytes(f1 + f2 + b"garbage-bytes")
    errs3 = {}
    got3 = list(events.iter_jsonl(str(p), read_errors=errs3))
    assert len(got3) == 3 and errs3[str(p)] == "invalid_zstd"
    # Complete compression bomb stays bounded in memory and reports size_limit.
    bomb = tmp_path / "bomb.jsonl.zstd"
    bomb_bytes = zstd.compress(b"a" * (8 << 20))
    bomb.write_bytes(bomb_bytes)
    import tracemalloc
    tracemalloc.start()
    try:
        data, err = events._read_zstd(str(bomb), 32769)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(data) == 32769 and err is None and peak < 2 << 20
    errs4 = {}
    assert list(events.iter_jsonl(str(bomb), max_bytes=32768, read_errors=errs4)) == []
    assert errs4[str(bomb)] == "size_limit"
    # Truncated 40 MiB bomb at default 40 MB limit must NOT decompress at all (zero amplification).
    big_trunc = tmp_path / "big_trunc.jsonl.zstd"
    big_trunc.write_bytes(zstd.compress(b"a" * (40 << 20))[:-1])
    tracemalloc.start()
    try:
        tdata, terr = events._read_zstd(str(big_trunc), 40_000_001)
        tpeak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert tdata == bytearray() and terr == "truncated_zstd" and tpeak < 512 * 1024


def test_v140_leakcheck_samefile_error_fails_closed(tmp_path, monkeypatch):
    wdir = tmp_path / "work"
    wdir.mkdir()
    kit = tmp_path / "kit"
    kit.mkdir()
    def fake_walk(root, **kw):
        kw["on_issue"]("link", "node_modules", "dangling link")
        return iter([])
    monkeypatch.setattr(run_bench.leakcheck, "safe_walk", fake_walk)
    monkeypatch.setattr(os.path, "samefile", lambda *a: (_ for _ in ()).throw(OSError("broken link")))
    out = []
    run_bench.leakcheck.scan_dir(str(wdir), out, label_root=False, nodekit=str(kit))
    assert any(h["term"] == "UNSAFE_LINK" and h["where"] == "scan:node_modules" for h in out)


def test_v140_js_preexisting_node_modules_blocked_in_docker_mode(tmp_path):
    tdir = tmp_path / "task"
    (tdir / "workspace" / "node_modules").mkdir(parents=True)
    wdir = tmp_path / "work"
    task = {"task_id": "js-ext", "grader": "polyglot_javascript"}
    with pytest.raises(ValueError, match="node_modules"):
        run_bench.stage_workspace(task, str(tdir), str(wdir), docker=True)


def test_v140_config_templates_match_rw_mount_policy():
    templates = [ROOT / "config.example.json", *sorted((ROOT / "configs").glob("*.example.json"))]
    assert len(templates) == 6
    for path in templates:
        doc = json.loads(path.read_text(encoding="utf-8"))
        note = doc.get("_docker_home_mount说明", "")
        assert "整个 DSH_HOME 可写" not in note, path.name
        assert "--unverified" in note and "仅允许当前 profile 可写" in note, path.name


def test_v140_check_tasks_rejects_preexisting_js_node_modules(tmp_path):
    root = tmp_path / "repo"
    tdir = root / "tasks" / "code-poly-javascript-bad"
    (tdir / "workspace" / "node_modules").mkdir(parents=True)
    (tdir / "hidden").mkdir(parents=True)
    (root / "manifest").mkdir(parents=True)
    task = {"task_id": "code-poly-javascript-bad", "dimension": "编程", "source": "self", "role": "main",
            "grader": "polyglot_javascript", "prompt": "solve", "test_files": ["a.spec.js"]}
    (tdir / "task.json").write_text(json.dumps(task), encoding="utf-8")
    (root / "manifest" / "manifest.csv").write_text(
        "task_id,dimension,source,role,grader\ncode-poly-javascript-bad,编程,self,main,polyglot_javascript\n",
        encoding="utf-8",
    )
    (root / "manifest" / "manifest.jsonl").write_text(json.dumps(task) + "\n", encoding="utf-8")
    p = subprocess.run([sys.executable, str(BENCH / "check_tasks.py"), "--root", str(root)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    assert p.returncode == 1 and "不得预置 node_modules" in p.stdout
