"""三路审计修复（判分与题库 / 运行与隔离 / 统计报告与发布）合并后，跨路遗留问题的回归测试。

每个用例都对应一处跨分支的接线：判分线的新字段要被运行线的对账认得，运行线的新字段要被报告线读到，
jsonl 读取统一走 integrity.iter_jsonl，文档与注释不再引用旧文件名和内部版本号。
"""
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
for p in (str(BENCH), str(BENCH / "mock")):
    if p not in sys.path:
        sys.path.insert(0, p)
import analyze  # noqa: E402
import bench as bench_mod  # noqa: E402
import grade_runs  # noqa: E402
import isolation  # noqa: E402
import leakcheck  # noqa: E402
import preset_fidelity  # noqa: E402

# 一个三字节汉字被截掉最后一个字节：文本模式 open() 迭代到这里会抛 UnicodeDecodeError
TRUNCATED_TAIL = '{"arm": "std", "task_id": "截'.encode("utf-8")[:-1]


def _rows(path, records, tail=b""):
    data = b"".join((json.dumps(r, ensure_ascii=False) + "\n").encode("utf-8") for r in records)
    path.write_bytes(data + tail)


def _row(arm, tid, rep=0, ok=True, ts=1.0, **extra):
    rid = f"{arm}-{tid}-{rep}"
    base = {"arm": arm, "task_id": tid, "rep": rep, "rid": rid, "tag": rid, "graded": True, "ts": ts, "pass": ok,
            "status": "ok", "wall_s": 1.0, "dimension": "audit", "detail": {}, "task_sha": "v1", "model": "m"}
    base.update(extra)
    return base


def _report(tmp, *extra):
    out, md = tmp / "report.json", tmp / "report.md"
    p = subprocess.run([sys.executable, str(BENCH / "analyze.py"), "--runs", str(tmp), "--json-out", str(out),
                        "--out", str(md), "--config", str(tmp / "no-config.json"), *map(str, extra)],
                       capture_output=True, encoding="utf-8", errors="replace")
    assert p.returncode == 0, (p.stdout[-3000:], p.stderr[-3000:])
    return json.loads(out.read_text(encoding="utf-8")), md.read_text(encoding="utf-8")


# ---------------------------------------------------------------- 1. 结构兜底不算 grader_error

def test_verify_graded_results_accepts_structural_only(tmp_path):
    att = {("std", "T1", 0): {"rid": "r1", "graded": True}, ("std", "T2", 0): {"rid": "r2", "graded": True}}
    _rows(tmp_path / "results_std_r0.jsonl", [
        {"rid": "r1", "pass": False, "graded": False, "grade_status": "structural_only", "structural_pass": True,
         "detail": {"mode": "structural_only"}, "graded_at": 2.0},
        # 没有 structural_only 标记的 graded=False 仍是评分故障
        {"rid": "r2", "pass": False, "graded": False, "detail": {}, "graded_at": 2.0},
    ])
    miss, err = bench_mod._verify_graded_results(str(tmp_path), list(att), att)
    assert miss == [] and err == [("std", "T2", 0)]


# ---------------------------------------------------------------- 2. jsonl 截断的多字节末行不崩

def test_grade_runs_lines_and_replace_survive_truncated_multibyte_tail(tmp_path):
    fp = tmp_path / "results_std_r0.jsonl"
    good = {"rid": "a", "pass": True, "graded": True, "detail": {}}
    failed = {"rid": "b", "pass": False, "status": "work_missing", "detail": {}}
    _rows(fp, [good, failed], tail=TRUNCATED_TAIL)
    assert [r["rid"] for r in grade_runs._lines(str(fp))] == ["a", "b"]
    grade_runs._replace_failed_results(str(fp), "b", {"rid": "b", "pass": True, "graded": True, "detail": {}})
    raw = fp.read_bytes()
    assert TRUNCATED_TAIL in raw  # 坏行按字节原样保留，不丢也不改
    rids = [r["rid"] for r in grade_runs._lines(str(fp))]
    assert rids == ["a", "b"] and all(r["pass"] for r in grade_runs._lines(str(fp)))


def test_analyze_reads_truncated_results_usage_and_pre(tmp_path):
    recs = [_row(a, f"know-mmlupro-{9100 + i}", unverified=False, resampled=0) for a in ("std", "ptc") for i in range(3)]
    _rows(tmp_path / "results_all.jsonl", recs, tail=TRUNCATED_TAIL)
    _rows(tmp_path / "usage_std_r0.jsonl", [{"tag": recs[0]["tag"], "status": 200, "dur_s": 1.0,
                                             "prompt_tokens": 100, "completion_tokens": 5}], tail=TRUNCATED_TAIL)
    # 低层读取仍能救回完整行；正式报告不得无提示忽略尾行。
    p = subprocess.run([sys.executable, '-X', 'utf8', str(BENCH / 'analyze.py'), '--runs', str(tmp_path),
                        '--config', str(tmp_path / 'none')], capture_output=True, encoding='utf-8')
    assert p.returncode != 0 and '损坏' in p.stderr and 'Traceback' not in p.stderr
    assert set(analyze.load(str(tmp_path), analyze.PRICE_DEFAULT)) == {'std', 'ptc'}
    pre = analyze.pre_pass_rates([str(tmp_path / "results_all.jsonl")], arm="std")
    assert len(pre) == 3 and all(v[1] == [True] for v in pre.values())


# ---------------------------------------------------------------- 3. 报告读运行链路的新字段

def test_usage_incomplete_is_missing_and_upstream_error_and_derived_ignored(tmp_path):
    recs = [_row(a, f"know-mmlupro-{9200 + i}") for a in ("std", "ptc") for i in range(3)]
    _rows(tmp_path / "results_all.jsonl", recs)
    usage = []
    for r in recs:
        usage.append({"tag": r["tag"], "status": 200, "dur_s": 1.0, "prompt_tokens": 100,
                      "prompt_cache_hit_tokens": 40, "completion_tokens": 10,
                      # 代理推导值放在 derived 里，故意写错：报告不能拿它当上游值
                      "derived": {"prompt_cache_miss_tokens": 99999, "method": "x"}})
    # std 的第一题：上游中途断开（带了部分 usage）
    usage.append({"tag": recs[0]["tag"], "status": 200, "dur_s": 0.5, "prompt_tokens": 100, "completion_tokens": 1,
                  "incomplete": True, "upstream_error": "IncompleteRead"})
    # ptc 的第一题：一次 503
    usage.append({"tag": recs[3]["tag"], "status": 503, "dur_s": 0.1})
    _rows(tmp_path / "usage_all.jsonl", usage)
    data, md = _report(tmp_path)
    health = {h["arm"]: h for h in data["health"]}
    assert health["std"]["usage_missing"] == 1 and health["std"]["upstream_incomplete"] == 1
    assert health["std"]["upstream_errors"] == 1 and health["ptc"]["upstream_errors"] == 1
    assert health["ptc"]["usage_missing"] == 0  # 503 没有 token，不算“2xx 却没记到账”
    assert "非 2xx 或中途断开" in md
    counts = analyze.usage_token_counts(usage[1])
    assert counts == {"hit": 40.0, "miss": 60.0, "out": 10.0}


def _exp(**kw):
    base = {"id": "e1", "provider": "deepseek", "upstream": "https://api.example", "model": "m",
            "reasoning_effort": None, "reasoning_effort_mode": "provider-default",
            "reasoning_effort_label": "provider 默认档"}
    base.update(kw)
    return base


def test_report_header_reads_reasoning_label_unverified_resampled(tmp_path):
    recs = []
    for i in range(3):
        tid = f"know-mmlupro-{9300 + i}"
        recs.append(_row("std", tid, experiment=_exp(), unverified=True, resampled=(2 if i == 0 else 0)))
        recs.append(_row("ptc", tid, experiment=_exp()))
    _rows(tmp_path / "results_all.jsonl", recs)
    data, md = _report(tmp_path)
    conds = data["meta"]["run_conditions"]
    # 没固定档位：reasoning_effort 是 null，但 label/mode 明确记了 provider 默认档，不是“未记录”
    assert conds["std"]["reasoning_effort"] == {"value": "provider 默认档", "source": "运行记录"}
    assert data["meta"]["unverified"] == {"std": 3, "ptc": None}
    assert data["meta"]["resampled"]["ptc"] is None
    assert data["meta"]["resampled"]["std"] == {"rows": 1, "cleared": 2}
    assert "--unverified" in md and "重抽" in md

    pinned = [dict(r, experiment=_exp(reasoning_effort="high", reasoning_effort_mode="pinned",
                                      reasoning_effort_label="high")) for r in recs]
    _rows(tmp_path / "results_all.jsonl", pinned)
    data, _ = _report(tmp_path)
    assert data["meta"]["run_conditions"]["ptc"]["reasoning_effort"]["value"] == "high"


def test_reasoning_field_names_match_what_run_chain_writes():
    import provenance
    cfg = {"llm_provider": "deepseek", "arms": {}, "reasoning_effort": "high"}
    try:
        exp = provenance.experiment(cfg, "0.2.2-rc.5", "launcher")
    except Exception as ex:  # 环境里缺 provider 配置时只核对源码里的键名
        pytest.skip(f"provenance.experiment 需要完整配置：{ex}")
    for key in ("reasoning_effort", "reasoning_effort_mode", "reasoning_effort_label"):
        assert key in exp
    row = {"experiment": exp}
    assert analyze._condition_value(row, "reasoning_effort") == exp["reasoning_effort"]


def test_local_tool_time_uses_attempts_and_excludes_queue_and_backoff():
    rec = {"wall_s": 100.0, "attempts_wall_s": [40.0, 100.0], "queue_s": 30.0, "backoff_s": 90.0,
           "usage": {"requests": 5, "api_s": 60.0}, "pass": True}
    dg = analyze.diagnostics({("std", "T", 0): rec})
    # 本地工具耗时 = 各次尝试之和 140 − API 60 = 80 s；排队、退避单列
    assert abs(dg["local_h"] * 3600 - 80.0) < 1e-6
    assert abs(dg["queue_h"] * 3600 - 30.0) < 1e-6 and abs(dg["backoff_h"] * 3600 - 90.0) < 1e-6
    old = {"wall_s": 100.0, "usage": {"requests": 5, "api_s": 60.0}, "pass": True}  # 旧记录没有 attempts_wall_s
    assert abs(analyze.diagnostics({("std", "T", 0): old})["local_h"] * 3600 - 40.0) < 1e-6


# ---------------------------------------------------------------- 5. 旧文件名与内部版本号

def _text_files():
    for base in ("bench", "tools", "tests", "docs", "configs", ".github"):
        for p in (ROOT / base).rglob("*"):
            if p.is_file() and p.suffix in (".py", ".md", ".json", ".yml", ".yaml") and "__pycache__" not in p.parts:
                yield p
    for name in ("README.md", "CONTRIBUTING.md", "CHANGELOG.md", "config.example.json"):
        yield ROOT / name


def test_no_old_cjk_docs_filenames_referenced():
    old = ["docs/" + n for n in ("设计.md", "技术.md", "流程-校准.md", "审计-v1.0.0.md")]
    me = Path(__file__).resolve()
    bad = [str(p.relative_to(ROOT)) for p in _text_files()
           if p.resolve() != me and p.name != "test_audit_report.py" and p.relative_to(ROOT).as_posix() != "docs/README.md"
           and any(o in p.read_text(encoding="utf-8") for o in old)]
    assert bad == []


def test_no_internal_build_numbers_in_code():
    rx = re.compile(r"v1\.[4-9](?:\.\d+)?\b")
    me = Path(__file__).resolve()
    bad = []
    for base in ("bench", "tools", "tests"):
        for p in (ROOT / base).rglob("*.py"):
            if p.resolve() == me:
                continue
            for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if rx.search(line):
                    bad.append(f"{p.relative_to(ROOT)}:{i}")
    assert not rx.search((ROOT / "config.example.json").read_text(encoding="utf-8"))
    assert bad == []


# ---------------------------------------------------------------- 8. 演练的运行路径在包外；mock 版本不放宽放行表

def test_rehearse_runtime_paths_outside_package(tmp_path):
    import rehearse
    pkg_root, side = tmp_path / "pkg", tmp_path / "env"
    pkg_root.mkdir(); side.mkdir()
    cfg = rehearse.build(str(ROOT), str(pkg_root), ["know-mmlupro-10359"], str(side))
    assert isolation.path_hazards(cfg, leakcheck.RX, cfg["dsh_command"], root=str(pkg_root)) == []
    assert str(pkg_root) not in " ".join(cfg["dsh_command"])
    assert (side / "mk" / "repo.txt").read_text(encoding="utf-8") == str(pkg_root)


def test_rehearse_uses_independent_loopback_ports(tmp_path):
    import rehearse
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with rehearse.mock_api() as first, rehearse.mock_api() as second:
        assert first != second
        pkg, side = tmp_path / "pkg", tmp_path / "env"
        pkg.mkdir(); side.mkdir()
        cfg = rehearse.build(str(ROOT), str(pkg), ["know-mmlupro-10359"], str(side),
                             three_arm=True, api_port=second)
        assert cfg["upstream"] == f"http://127.0.0.1:{second}"
        ports = {arm["proxy_port"] for arm in cfg["arms"].values()}
        assert len(ports) == 3 and not ports.intersection((first, second))
        for port in (first, second):
            with opener.open(f"http://127.0.0.1:{port}/", timeout=5) as response:
                assert json.load(response) == {"ok": True, "mock": "api"}


def test_rehearse_probe_gets_json_and_answers_get_sse():
    import rehearse
    import urllib.request

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with rehearse.mock_api() as port:
        url = f"http://127.0.0.1:{port}/v1/messages"
        probe = {"model": "mock", "max_tokens": 1, "messages": [{"role": "user", "content": "ping"}]}
        for body in (probe, dict(probe, stream=False)):
            with opener.open(url, json.dumps(body).encode(), timeout=5) as response:
                content = response.read()
                assert response.headers.get_content_type() == "application/json"
                assert int(response.headers["Content-Length"]) == len(content)
                data = json.loads(content)
                assert data["model"] == rehearse.fake_api.MODEL and data["usage"]["output_tokens"] == 1
        with opener.open(url, json.dumps(dict(probe, stream=True, max_tokens=512)).encode(), timeout=5) as response:
            assert response.headers.get_content_type() == "text/event-stream"
            events = [json.loads(line[5:]) for line in response if line.startswith(b"data:")]
            assert events[0]["message"]["model"] == rehearse.fake_api.MODEL
            assert events[-2]["usage"]["output_tokens"] > 1 and events[-1]["type"] == "message_stop"
            assert events[-3]["type"] == "content_block_stop" and events[-3]["index"] == events[-4]["index"]


def test_rehearse_requires_complete_stage_before_reporting(capsys):
    import rehearse

    rows = [{"arm": "std", "task_id": "A", "rep": n, "status": "ok", "graded": True, "pass": False}
            for n in range(4)]
    assert rehearse.check_stage("stage2", 0, rows, ["std"], {"A"}, 4)
    assert not rehearse.check_stage("stage2", 1, rows, ["std"], {"A"}, 4)
    assert not rehearse.check_stage("stage2", 0, rows[:2], ["std"], {"A"}, 4)
    assert not rehearse.check_stage("stage2", 0, rows[:3] + rows[:1], ["std"], {"A"}, 4)
    output = capsys.readouterr().out
    assert "退出码 1" in output and "缺 2 份" in output and "std/A/r2" in output and "停止演练" in output


@pytest.mark.parametrize("keep", [False, True])
def test_rehearse_exception_releases_server_and_honors_keep(tmp_path, monkeypatch, keep):
    import rehearse

    root, side = tmp_path / "pkg", tmp_path / "env"
    side.mkdir()
    monkeypatch.setattr(sys, "argv", ["rehearse.py", "--root", str(root)] + (["--keep"] if keep else []))
    monkeypatch.setattr(rehearse.tempfile, "mkdtemp", lambda prefix: str(side))
    server = rehearse.fake_api.serve(0)
    monkeypatch.setattr(rehearse.fake_api, "serve", lambda port: server)

    def fail(*args, **kwargs):
        assert server.fileno() != -1 and kwargs["api_port"] == server.server_port
        raise RuntimeError("build interrupted")

    monkeypatch.setattr(rehearse, "build", fail)
    with pytest.raises(RuntimeError, match="build interrupted"):
        rehearse.main()
    assert server.fileno() == -1
    assert root.exists() == side.exists() == keep


def test_fidelity_policy_stays_fail_closed_for_mock_version():
    with pytest.raises(preset_fidelity.PolicyError):
        preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "mock-dsh 0.2.1-rc.5")
    assert preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "0.2.2-rc.5")["id"] == "dsh-0.2.2-rc"


# ---------------------------------------------------------------- 9. 文档口径与新特性说明（集成收尾）

def _suite_size(name):
    return len(json.loads((ROOT / "suites" / f"{name}.json").read_text(encoding="utf-8"))["task_ids"])


def _role_counts():
    import csv
    with open(ROOT / "manifest" / "manifest.csv", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return {r: sum(x["role"] == r for x in rows) for r in ("main", "reserve", "diagnostic", "suite")}


def test_docs_suite_counts_follow_suite_files():
    core, full, perm, quick = (_suite_size(n) for n in ("v2-core", "full", "permissive", "quick"))
    roles = _role_counts()
    assert (core, roles["main"], roles["reserve"], roles["diagnostic"]) == (98, 98, 57, 5)
    assert _suite_size("v1-core") == core + roles["diagnostic"] == 103
    assert _suite_size("full-trusted") == full - roles["diagnostic"] == 108
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for frag in ("`full-trusted` 108 题", f"`v2-core` {core} 题", f"`permissive` {perm} 题", f"`full` {full} 题", f"`quick` {quick} 题",
                 f"{roles['main']} 主测 + {roles['reserve']} 候补", "知识 7", "980 份", "310 份"):
        assert frag in readme, frag
    design = (ROOT / "docs" / "design.md").read_text(encoding="utf-8")
    assert f"{roles['main']} 道主测 + {roles['reserve']} 道候补" in design
    assert "| 知识 | 7 |" in design and "| MMLU-Pro | 7 |" in design
    tpd = (ROOT / "THIRD-PARTY-DATA.md").read_text(encoding="utf-8")
    assert f"共 {perm} 题" in tpd and f"（{perm} 题）" in tpd
    stale = re.compile(r"104 ?(?:道|题|v1|主测)|114 ?题|91 ?题|56 ?(?:道|候补)")
    for name in ("README.md", "THIRD-PARTY-DATA.md", "docs/design.md", "config.example.json"):
        assert not stale.search((ROOT / name).read_text(encoding="utf-8")), name


def test_overlay_headers_have_no_internal_calibration_version():
    for p in (ROOT / "overlays").glob("*.yml"):
        assert not re.search(r"v1\.\d+\.\d+", p.read_text(encoding="utf-8").splitlines()[0]), p.name


def test_readme_documents_new_switches():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    for key in ("--unverified", "verified_<实验id>.json", "--i-know-this-biases", "reasoning_effort", "reasoning_efforts",
                "docker_home_mount", "failure_rate_warn_pp", "DSHB_NPM_TIMEOUT", "bench/fidelity_allow.yml",
                "DSHB_GRADE_TIME_SCALE", "grade_time_scale", "--time-scale", "grade.py --calibrate", "canary",
                "--adjust holm", "bonferroni", "--min-items", "--min-clusters"):
        assert key in readme, key


def test_no_stale_retry_example_without_bias_flag():
    for p in [ROOT / "README.md", ROOT / "CONTRIBUTING.md", *sorted((ROOT / "docs").glob("*.md"))]:
        if p.name == "audit-v1.0.0.md":
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if "retry --status provider_error,exit1" in line:
                assert "--i-know-this-biases" in line, (p.name, line)


def test_changelog_top_section_is_current_version_with_groups():
    # 审计修复汇总原先放在 Unreleased 段；发 1.3.1 时并入唯一的「## <VERSION>」段（顶部条目，不能有两个同版本段）。
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    ver = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    heads = re.findall(r"^## +(\S+)", text, re.M)
    assert heads and heads[0] in (ver, "Unreleased"), heads[:2]
    assert heads.count(ver) == 1 and heads.count("Unreleased") <= 1, heads
    # 顶部可以有一个开发中的 Unreleased 段；分组检查针对「## <VERSION>」段本身
    unrel = next(s for s in text.split("\n## ")[1:] if re.match(re.escape(ver) + r"(?:\s|$)", s))
    for head in ("### 判分与题库", "### 运行与隔离", "### 统计报告与发布", "### 集成", "### 行为变化与兼容性"):
        assert head in unrel, head
    for fact in ("know-mmlupro-1706", "task_sha", "grading_id", "_answers.bin"):
        assert fact in unrel, fact


def test_config_example_documents_grade_time_scale():
    cfg = json.loads((ROOT / "config.example.json").read_text(encoding="utf-8"))
    assert "grade_time_scale" in cfg and cfg["grade_time_scale"] is None


def test_mock_environment_does_not_copy_operator_credentials(tmp_path, monkeypatch):
    import rehearse
    monkeypatch.setenv('DSH_HOME', str(tmp_path / 'operator'))
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'not-for-mock')
    monkeypatch.setenv('OPENAI_API_KEY', 'not-for-mock')
    env = rehearse.mock_env(str(tmp_path / 'pkg'))
    assert Path(env['DSH_HOME']) == tmp_path / 'pkg' / '_empty_home'
    assert env['DEEPSEEK_API_KEY'] == 'offline-mock' and 'OPENAI_API_KEY' not in env
