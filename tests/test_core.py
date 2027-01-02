"""Core regression tests for DSH-Bench runner, grader, analysis, and fidelity checks."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BENCH = os.path.join(ROOT, "bench")
if BENCH not in sys.path:
    sys.path.insert(0, BENCH)

import analyze  # noqa: E402
import answers  # noqa: E402
import bench as bench_mod  # noqa: E402
import grade  # noqa: E402
import preset_fidelity  # noqa: E402
import scorecard  # noqa: E402


class TestAnswersXor(unittest.TestCase):
    def test_xor_matches_naive_and_roundtrips(self):
        key = answers.KEY
        n = len(key)
        for data in (b"", b"a", b"hello world" * 7, bytes(range(256)) * 500):
            expected = bytes(b ^ key[i % n] for i, b in enumerate(data))
            got = answers._xor(data)
            self.assertEqual(got, expected)
            self.assertEqual(answers._xor(got), data)


class TestGradeReadingAndParsing(unittest.TestCase):
    def test_read_decodes_utf8_utf16_gbk_and_respects_limit(self):
        with tempfile.TemporaryDirectory() as td:
            text = "华东,12,345.67\n答案：D\n"
            for name, enc in (("u8.txt", "utf-8"), ("u8bom.txt", "utf-8-sig"),
                              ("u16.txt", "utf-16"), ("u16le.txt", "utf-16-le"), ("gbk.txt", "gbk")):
                p = os.path.join(td, name)
                with open(p, "w", encoding=enc, newline="") as f:
                    f.write(text)
                self.assertEqual(grade.read(p), text, f"failed decoding {name}")
            big = os.path.join(td, "big.txt")
            with open(big, "wb") as f:
                f.write(b"x" * 100)
            self.assertEqual(len(grade.read(big, limit=16)), 16)

    def test_read_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            real = os.path.join(td, "secret.txt")
            link = os.path.join(td, "ANSWER.txt")
            with open(real, "w", encoding="utf-8") as f:
                f.write("B")
            try:
                os.symlink(real, link)
            except (OSError, NotImplementedError):
                self.skipTest("symlink creation not permitted in this environment")
            self.assertIsNone(grade.read(link))

    def test_mcq_and_exact_int_parsing(self):
        self.assertEqual(grade._mcq_pick("d", "ABCD"), ("D", False))
        self.assertEqual(grade._mcq_pick("答案：D\n理由：其余选项 A、C 都不符", "ABCD"), ("D", False))
        self.assertEqual(grade._mcq_pick("B 和 C 都不对", "ABCD"), (None, True))

        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "task")
            rdir = os.path.join(td, "run")
            os.makedirs(os.path.join(tdir, "hidden"))
            os.makedirs(rdir)
            json.dump({"answer": 342}, open(os.path.join(tdir, "hidden", "answer.json"), "w", encoding="utf-8"))
            for body in ("342", "答案是 342。（过程：500+734 得出）", "选择方案 2 后，答案：342"):
                open(os.path.join(rdir, "ANSWER.txt"), "w", encoding="utf-8").write(body)
                res = grade.g_exact_int({}, tdir, rdir)
                self.assertTrue(res["pass"], f"failed on {body!r}: {res}")

    def test_json_eq_distinguishes_bool_and_int(self):
        self.assertFalse(grade._json_eq(True, 1))
        self.assertFalse(grade._json_eq(False, 0))
        self.assertFalse(grade._json_eq([True, 2], [1, 2]))
        self.assertFalse(grade._json_eq({"ok": 1}, {"ok": True}))
        self.assertTrue(grade._json_eq({"ok": True, "vals": [1, 0, False]}, {"ok": True, "vals": [1, 0, False]}))


class TestCanaryAndCliValidation(unittest.TestCase):
    def test_canary_must_not_checks_own_row_block(self):
        dump = (
            "- id: tool-subagent\n"
            "  config:\n"
            "    modelSelection: true\n"
            "- id: compaction-basic\n"
            "  config:\n"
            "    thresholdRatio: 0.25\n"
            "- id: llm-deepseek\n"
            "  config:\n"
            "    baseURL: http://127.0.0.1:8701/anthropic\n"
        )
        cfg = {
            "arms": {
                "std": {
                    "proxy_port": 8701,
                    "expect": {
                        "rules": 0,
                        "mustHave": {"tool-subagent": "modelSelection: true"},
                        "mustNot": {"compaction-basic": "thresholdRatio"},
                    },
                }
            }
        }
        checks = bench_mod.canary(cfg, "std", dump)
        by_msg = {msg: ok for ok, msg in checks}
        self.assertFalse(by_msg['compaction-basic 不应有「thresholdRatio」'])

        # Also works when mustHave is empty (previously raised UnboundLocalError)
        cfg_no_have = {
            "arms": {
                "std": {
                    "proxy_port": 8701,
                    "expect": {
                        "rules": 0,
                        "mustNot": {"compaction-basic": "thresholdRatio"},
                    },
                }
            }
        }
        checks2 = bench_mod.canary(cfg_no_have, "std", dump)
        self.assertFalse(dict((m, o) for o, m in checks2)['compaction-basic 不应有「thresholdRatio」'])

    def test_stage_only_rejects_typo_without_batch(self):
        import types
        orig = bench_mod.cfg_load
        try:
            bench_mod.cfg_load = lambda: {
                "arms": {"std": {"enabled": True, "proxy_port": 8701}},
                "stages": {"stage1": {"arms": ["std"], "rep_from": 0, "rep_to": 1, "slots_per_arm": 1}},
            }
            args = types.SimpleNamespace(only=["nonexistent-task-id-xyz"], batch=None, no_gate=True)
            rc = bench_mod.cmd_stage(args, "stage1")
            self.assertEqual(rc, 2)
        finally:
            bench_mod.cfg_load = orig


class TestAnalyzeAndScorecard(unittest.TestCase):
    def _write_runs(self, td):
        # Two tasks, two arms, numeric ts deduplication + usage_missing on one task
        res_std = [
            {"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "s1_old", "dimension": "知识",
             "status": "ok", "wall_s": 10.0, "graded": True, "pass": False, "tag": "s1_old", "ts": 999.0, "host": "linux", "detail": {}},
            {"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "s1_new", "dimension": "知识",
             "status": "ok", "wall_s": 10.0, "graded": True, "pass": True, "tag": "s1_new", "ts": 1000.0, "host": "linux", "detail": {}},
            {"arm": "std", "task_id": "know-mmlupro-2", "rep": 0, "rid": "s2", "dimension": "知识",
             "status": "ok", "wall_s": 20.0, "graded": True, "pass": True, "tag": "s2", "ts": 1001.0, "host": "linux", "detail": {}},
        ]
        res_ptc = [
            {"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "p1", "dimension": "知识",
             "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "p1", "ts": 1000.0, "host": "linux", "detail": {}},
            {"arm": "ptc", "task_id": "know-mmlupro-2", "rep": 0, "rid": "p2", "dimension": "知识",
             "status": "ok", "wall_s": 15.0, "graded": True, "pass": True, "tag": "p2", "ts": 1001.0, "host": "linux", "detail": {}},
        ]
        # Notice p2 has NO usage record (usage_missing=True); p1 has half the cost of s1_new
        usage_std = [
            {"tag": "s1_new", "input_tokens": 1000, "cache_read_input_tokens": 0, "output_tokens": 1000},
            {"tag": "s2", "input_tokens": 9000, "cache_read_input_tokens": 0, "output_tokens": 9000},
        ]
        usage_ptc = [
            {"tag": "p1", "input_tokens": 500, "cache_read_input_tokens": 0, "output_tokens": 500},
        ]
        for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_r0.jsonl", res_ptc),
                         ("usage_std_r0.jsonl", usage_std), ("usage_ptc_r0.jsonl", usage_ptc)):
            with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                for r in rows:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")

    def test_analyze_numeric_ts_and_usage_missing_alignment(self):
        with tempfile.TemporaryDirectory() as td:
            self._write_runs(td)
            loaded = analyze.load(td, analyze.PRICE_DEFAULT)
            # Numeric ts: 1000.0 > 999.0 (string comparison "1000.0" < "999.0" would pick s1_old!)
            self.assertEqual(loaded["std"][("know-mmlupro-1", 0)]["rid"], "s1_new")
            self.assertTrue(loaded["std"][("know-mmlupro-1", 0)]["pass"])
            self.assertTrue(loaded["ptc"][("know-mmlupro-2", 0)]["usage_missing"])

            # Run both analyze.py and scorecard.py and verify identical cost_ratio = 0.50 (paired on task 1 only)
            out_md = os.path.join(td, "report.md")
            sc_out = os.path.join(td, "scorecard")
            env = dict(os.environ, PYTHONUTF8="1")
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                 "--runs", td, "--base", "std", "--out", out_md],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            self.assertIn("0.50 [0.50, 0.50]", open(out_md, encoding="utf-8").read())

            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "scorecard.py"),
                                 "--runs", td, "--base", "std", "--out", sc_out],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            sc = json.load(open(sc_out + ".json", encoding="utf-8"))
            self.assertAlmostEqual(sc["cost"]["ptc"]["cost_ratio"], 0.5, places=6)

    def test_scorecard_empty_runs_exits_cleanly(self):
        with tempfile.TemporaryDirectory() as td:
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run([sys.executable, os.path.join(BENCH, "scorecard.py"),
                                "--runs", td, "--base", "std", "--out", os.path.join(td, "sc")],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 1)
            self.assertNotIn("Traceback", p.stderr)


class TestPresetFidelityAndCalibrate(unittest.TestCase):
    def test_eff_disabled_respects_platform(self):
        self.assertTrue(preset_fidelity.eff_disabled("JS:process.platform === 'win32'", is_win=True))
        self.assertFalse(preset_fidelity.eff_disabled("JS:process.platform === 'win32'", is_win=False))
        self.assertFalse(preset_fidelity.eff_disabled("JS:process.platform !== 'win32'", is_win=True))
        self.assertTrue(preset_fidelity.eff_disabled("JS:process.platform !== 'win32'", is_win=False))

    def test_short_dump_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            dump = os.path.join(td, "short.dump.txt")
            open(dump, "w", encoding="utf-8").write("- id: a\n- id: b\n")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run(
                [sys.executable, os.path.join(BENCH, "preset_fidelity.py"),
                 "--arm", "std", "--preset", "standard", "--preset-file", os.devnull, "--dump", dump],
                capture_output=True, text=True, encoding="utf-8", env=env,
            )
            self.assertEqual(p.returncode, 2)

    def test_calibrate_dry_does_not_write_output(self):
        with tempfile.TemporaryDirectory() as td:
            runs = os.path.join(td, "runs_pre")
            os.makedirs(runs)
            out = os.path.join(td, "final_ids.json")
            open(os.path.join(runs, "results_std_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "know-mmlupro-8263", "rep": 0, "status": "ok",
                            "graded": True, "pass": True, "detail": {}}) + "\n"
            )
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run(
                [sys.executable, os.path.join(BENCH, "calibrate.py"),
                 "--tasks", os.path.join(ROOT, "tasks"), "--runs", runs, "--arm", "std", "--out", out, "--dry"],
                capture_output=True, text=True, encoding="utf-8", env=env,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertFalse(os.path.exists(out))


class TestV12SuitesClustersAttributionAndSnapshots(unittest.TestCase):
    def test_suites_integrity_and_cluster_mapping(self):
        import suites
        rows = {r["name"]: r for r in suites.summarize_suites(ROOT)}
        for name in ("v1-core", "v2-core", "quick", "plugin-stress", "permissive", "full"):
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["missing"], [])
        # 审计 G-10：know-mmlupro-1706 移到候补，v1-core 104 → 103 题、87 → 86 簇
        self.assertEqual(rows["v1-core"]["n_tasks"], 103)
        self.assertEqual(rows["v1-core"]["n_clusters"], 86)
        self.assertEqual(rows["v2-core"]["n_tasks"], 98)
        self.assertEqual(rows["v2-core"]["n_clusters"], 81)
        self.assertEqual(rows["plugin-stress"]["n_tasks"], 10)
        self.assertEqual(rows["plugin-stress"]["n_clusters"], 10)
        self.assertEqual(rows["quick"]["n_tasks"], 24)
        self.assertEqual(rows["quick"]["n_clusters"], 24)
        self.assertEqual(rows["full"]["n_tasks"], 113)
        self.assertEqual(rows["full-trusted"]["n_tasks"], 108)
        self.assertEqual(rows["full-trusted"]["n_clusters"], 91)
        self.assertEqual(rows["permissive"]["n_tasks"], 85)
        self.assertEqual(suites.cluster_of("long-chain-32-100"), "long-chain")
        self.assertEqual(suites.cluster_of("long-needle-aggr-L-0"), "long-needle-aggr")
        self.assertEqual(suites.cluster_of("code-repo-ledger-0"), "code-repo-ledger")
        self.assertEqual(suites.cluster_of("pipe-batch-logagg-0"), "pipe-batch-logagg")

    def test_cluster_bootstrap_widens_ci_for_correlated_cluster(self):
        # 1 cluster of 10 failing tasks + 10 singleton passing tasks:
        # cluster bootstrap has much higher variance than assuming all 20 tasks are independent
        items = [(0.0, 1.0)] * 10 + [(1.0, 0.0)] * 10
        lo_item, hi_item = analyze.bootstrap(items, lambda s: sum(a - b for a, b in s) / len(s) * 100, n=2000)
        clusters = [[(0.0, 1.0)] * 10] + [[(1.0, 0.0)] for _ in range(10)]
        lo_cl, hi_cl = analyze.bootstrap_clusters(clusters, n=2000)
        self.assertGreater(hi_cl - lo_cl, (hi_item - lo_item) * 1.3)

    def test_diagnostics_compaction_local_time_and_disagreements(self):
        with tempfile.TemporaryDirectory() as td:
            res_std = [
                {"arm": "std", "task_id": "code-repo-ledger-0", "rep": 0, "rid": "s1", "dimension": "编程",
                 "status": "ok", "wall_s": 50.0, "graded": True, "pass": True, "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}},
                {"arm": "std", "task_id": "pipe-batch-logagg-0", "rep": 0, "rid": "s2", "dimension": "日常办公",
                 "status": "ok", "wall_s": 30.0, "graded": True, "pass": True, "tag": "s2", "ts": 101.0, "host": "linux", "detail": {}},
            ]
            res_ptc = [
                {"arm": "ptc", "task_id": "code-repo-ledger-0", "rep": 0, "rid": "p1", "dimension": "编程",
                 "status": "ok", "wall_s": 25.0, "graded": True, "pass": False, "tag": "p1", "ts": 100.0, "host": "linux", "detail": {"failed": 1}},
                {"arm": "ptc", "task_id": "pipe-batch-logagg-0", "rep": 0, "rid": "p2", "dimension": "日常办公",
                 "status": "ok", "wall_s": 15.0, "graded": True, "pass": True, "tag": "p2", "ts": 101.0, "host": "linux", "detail": {}},
            ]
            # p1 shows a compaction drop: 20k -> 9k prompt tokens (< 0.75 * 20k)
            usage_std = [
                {"tag": "s1", "ts": 1, "dur_s": 20.0, "input_tokens": 10000, "cache_read_input_tokens": 0, "output_tokens": 500, "tool_calls": 2},
                {"tag": "s2", "ts": 2, "dur_s": 10.0, "input_tokens": 8000, "cache_read_input_tokens": 0, "output_tokens": 300, "tool_calls": 1},
            ]
            usage_ptc = [
                {"tag": "p1", "ts": 1, "dur_s": 8.0, "input_tokens": 20000, "cache_read_input_tokens": 0, "output_tokens": 400, "tool_calls": 3},
                {"tag": "p1", "ts": 2, "dur_s": 7.0, "input_tokens": 9000, "cache_read_input_tokens": 0, "output_tokens": 400, "tool_calls": 1},
                {"tag": "p2", "ts": 3, "dur_s": 10.0, "input_tokens": 6000, "cache_read_input_tokens": 0, "output_tokens": 200, "tool_calls": 2},
            ]
            for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_r0.jsonl", res_ptc),
                             ("usage_std_r0.jsonl", usage_std), ("usage_ptc_r0.jsonl", usage_ptc)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")
            loaded = analyze.load(td, analyze.PRICE_DEFAULT)
            dg = analyze.diagnostics(loaded["ptc"])
            self.assertEqual(dg["comp_n"], 1)
            # API 区间取并集：p1 的 [1,9] 与 [2,9] 重叠只算 8 秒，p2 的 [3,13] 算 10 秒；
            # 不能把重叠请求的时长相加（旧口径 25 秒会高估 API、低估本地工具耗时）。
            self.assertAlmostEqual(dg["api_h"], 18.0 / 3600.0, places=6)
            self.assertAlmostEqual(dg["local_h"], 22.0 / 3600.0, places=6)
            md = analyze.build_disagreements_md(loaded, "std")
            self.assertIn("code-repo-ledger-0", md)
            self.assertNotIn("pipe-batch-logagg-0", md)

            # Export baseline snapshot and compare ptc-only dir against frozen std snapshot
            import snapshot
            snap_p = os.path.join(td, "std.snap.json")
            snapshot.export_snapshot(td, "std", snap_p, suite_name="plugin-stress")
            td_new = os.path.join(td, "new_runs")
            os.makedirs(td_new)
            for fn in ("results_ptc_r0.jsonl", "usage_ptc_r0.jsonl"):
                open(os.path.join(td_new, fn), "w", encoding="utf-8").write(open(os.path.join(td, fn), encoding="utf-8").read())
            out_md = os.path.join(td, "snap_report.md")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run(
                [sys.executable, os.path.join(BENCH, "analyze.py"),
                 "--runs", td_new, "--base", "std", "--baseline", snap_p, "--out", out_md],
                capture_output=True, text=True, encoding="utf-8", env=env,
            )
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = open(out_md, encoding="utf-8").read()
            self.assertIn("冻结基线快照", rep)
            self.assertIn("簇级 95% CI", rep)
            self.assertIn("插件诊断与耗时归因", rep)

    def test_json_strict_rejects_extra_keys_and_bool_int(self):
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "task")
            rdir = os.path.join(td, "run")
            os.makedirs(os.path.join(tdir, "hidden"))
            os.makedirs(rdir)
            json.dump({"file": "out.json", "json": {"a": 1, "b": True}},
                      open(os.path.join(tdir, "hidden", "expected.json"), "w", encoding="utf-8"))
            # Extra key must fail
            json.dump({"a": 1, "b": True, "extra": 0}, open(os.path.join(rdir, "out.json"), "w", encoding="utf-8"))
            self.assertFalse(grade.g_json_strict({}, tdir, rdir)["pass"])
            # Bool/int confusion must fail
            json.dump({"a": True, "b": 1}, open(os.path.join(rdir, "out.json"), "w", encoding="utf-8"))
            self.assertFalse(grade.g_json_strict({}, tdir, rdir)["pass"])
            # Exact match passes
            json.dump({"a": 1, "b": True}, open(os.path.join(rdir, "out.json"), "w", encoding="utf-8"))
            self.assertTrue(grade.g_json_strict({}, tdir, rdir)["pass"])

    def test_preset_to_overlay_roundtrip(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o
        sample = """- insert:
    - id: preset-demo-lean
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: demo-lean
        plugins:
          - id: persona
            config:
              suffix: |-
                FLASH OPERATING RULES
                1. Rule one.
                2. Rule two.
          - id: compaction-basic
            config:
              thresholdRatio: 0.25
          - id: tool-result-pruner
            config:
              thresholdChars: 8192
          - id: tool-workflow
            disabled: true
          - id: tool-presentation
            config:
              mode: ptc
          - id: time-context
"""
        with tempfile.TemporaryDirectory() as td:
            pf_path = os.path.join(td, "demo.patch.yml")
            open(pf_path, "w", encoding="utf-8").write(sample)
            prows = preset_fidelity.preset_rows("demo-lean", "", pf_path)
            rows, expect, skipped = p2o.translate_preset(prows)
            yml = p2o.render_yaml("demo-lean", "demo.patch.yml", rows, skipped)
            buckets = preset_fidelity.compare(prows, yml, preset_fidelity.DEFAULT_ALLOW)
            self.assertEqual(buckets["mismatch"], [])
            self.assertEqual(expect["rules"], 2)
            self.assertTrue(expect["ptc"])
            self.assertEqual(expect["marker"], "FLASH OPERATING RULES")
            self.assertEqual(expect["mustHave"]["compaction-basic"], "thresholdRatio: 0.25")

    def test_preset_to_overlay_v35_hybrid_and_js_compaction(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o
        sample = """- insert:
    - id: preset-flash-lean-ptc-v3-5
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: flash-lean-ptc-v3-5
        plugins:
          - id: persona
            config:
              suffix: |-
                FLASH OPERATING RULES
                1. Rule one.
                2. Rule two.
          - id: compaction-basic
            config: !!js ((c0,p)=>{const o={thresholdRatio:(()=>{const ur=NaN;return ur===ur?ur:0.25})(),retainTokens:(()=>{const ur=NaN;return ur===ur?ur:20000})(),auto:(()=>{return true})()};return o})(ctx,process)
          - id: tool-result-pruner
            config:
              thresholdChars: 8192
          - id: tool-workflow
            disabled: true
          - id: tool-presentation
            name: 'dsh-flash-presets/hybrid'
"""
        with tempfile.TemporaryDirectory() as td:
            pf_path = os.path.join(td, "v35.patch.yml")
            open(pf_path, "w", encoding="utf-8").write(sample)
            prows = preset_fidelity.preset_rows("flash-lean-ptc-v3-5", "", pf_path)
            rows, expect, skipped = p2o.translate_preset(prows)
            yml = p2o.render_yaml("flash-lean-ptc-v3-5", "v35.patch.yml", rows, skipped)
            buckets = preset_fidelity.compare(prows, yml, preset_fidelity.DEFAULT_ALLOW)
            self.assertEqual(buckets["mismatch"], [])
            self.assertTrue(expect["ptc"])
            self.assertEqual(expect["toolsAny"], ["run_code"])
            self.assertEqual(expect["toolsNone"], ["read"])
            self.assertEqual(expect["mustHave"]["compaction-basic"], "thresholdRatio: 0.25")
            cb_row = next(r for r in rows if r["id"] == "compaction-basic")
            self.assertEqual(cb_row["config"], {"thresholdRatio": 0.25, "retainTokens": 20000, "auto": True})

    def test_preset_to_overlay_v044_per_key_js_dict(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o
        sample = """- insert:
    - id: preset-flash-lean-ptc-v3-5
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: flash-lean-ptc-v3-5
        plugins:
          - id: persona
            config:
              suffix: |-
                FLASH OPERATING RULES
                1. Rule one.
          - id: compaction-basic
            config:
              thresholdRatio: !!js ((c0,p)=>{const ur=NaN;return ur===ur?ur:0.25})(ctx,process)
              retainTokens: !!js ((c0,p)=>{const ur=NaN;return ur===ur?ur:20000})(ctx,process)
              compactionRetries: 1
              auto: !!js ((c0,p)=>{if(typeof u?.auto==="boolean")return u.auto;return true})(ctx,process)
          - id: tool-presentation
            name: 'dsh-flash-presets/hybrid'
"""
        with tempfile.TemporaryDirectory() as td:
            pf_path = os.path.join(td, "v044.patch.yml")
            open(pf_path, "w", encoding="utf-8").write(sample)
            prows = preset_fidelity.preset_rows("flash-lean-ptc-v3-5", "", pf_path)
            rows, expect, skipped = p2o.translate_preset(prows)
            yml = p2o.render_yaml("flash-lean-ptc-v3-5", "v044.patch.yml", rows, skipped)
            buckets = preset_fidelity.compare(prows, yml, preset_fidelity.DEFAULT_ALLOW)
            self.assertEqual(buckets["mismatch"], [])
            cb_row = next(r for r in rows if r["id"] == "compaction-basic")
            self.assertEqual(
                cb_row["config"],
                {"thresholdRatio": 0.25, "retainTokens": 20000, "compactionRetries": 1, "auto": True},
            )
            self.assertEqual(expect["mustHave"]["compaction-basic"], "thresholdRatio: 0.25")

    def test_preset_v045_conditional_retain_tail_by_dsh_version(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o
        sample = """- insert:
    - id: preset-flash-lean-ptc-v3-5-balance
      name: '@deepseek-ai/dsh-agent-preset'
      config:
        id: flash-lean-ptc-v3-5-balance
        plugins:
          - id: persona
            config:
              suffix: |-
                FLASH BALANCE RULES (correctness and root cause over turn count):
                1. Verify, don't assume.
                2. Pivot when stuck.
                3. Keep tool use lean.
                4. Scope and secrets.
          - id: compaction-basic
            config: !!js ((c0,p)=>{const o={thresholdRatio:(()=>{const ur=NaN;return ur===ur?ur:0.35})(),retainTokens:(()=>{const ur=NaN;return ur===ur?ur:20000})(),auto:(()=>{return true})()};if(c0?.fiber?.runtime?.Config?.dict?.retainTail)o.retainTail=u?.retainTail!==false;return o})(ctx,process)
          - id: tool-presentation
            name: 'dsh-flash-presets/hybrid'
"""
        with tempfile.TemporaryDirectory() as td:
            pf_path = os.path.join(td, "v045-bal.patch.yml")
            open(pf_path, "w", encoding="utf-8").write(sample)
            prows = preset_fidelity.preset_rows("flash-lean-ptc-v3-5-balance", "", pf_path)

            # DSH 0.3.0-rc.4: omit retainTail
            rows_03, expect_03, skipped_03 = p2o.translate_preset(prows, dsh_version="0.3.0-rc.4")
            cb_03 = next(r for r in rows_03 if r["id"] == "compaction-basic")
            self.assertEqual(cb_03["config"], {"thresholdRatio": 0.35, "retainTokens": 20000, "auto": True})
            self.assertEqual(expect_03["marker"], "FLASH BALANCE RULES")
            self.assertEqual(expect_03["rules"], 4)
            yml_03 = p2o.render_yaml("flash-lean-ptc-v3-5-balance", "v045-bal.patch.yml", rows_03, skipped_03)
            self.assertEqual(
                preset_fidelity.compare(prows, yml_03, preset_fidelity.DEFAULT_ALLOW, dsh_version="0.3.0-rc.4")["mismatch"],
                [],
            )

            # DSH 0.4.0-alpha.1: include retainTail: True
            rows_04, _expect_04, skipped_04 = p2o.translate_preset(prows, dsh_version="0.4.0-alpha.1")
            cb_04 = next(r for r in rows_04 if r["id"] == "compaction-basic")
            self.assertEqual(
                cb_04["config"],
                {"thresholdRatio": 0.35, "retainTokens": 20000, "auto": True, "retainTail": True},
            )
            yml_04 = p2o.render_yaml("flash-lean-ptc-v3-5-balance", "v045-bal.patch.yml", rows_04, skipped_04)
            # Aligns with explicit 0.4.0-alpha.1 AND with unspecified dsh_version (conditional retainTail aware)
            self.assertEqual(
                preset_fidelity.compare(prows, yml_04, preset_fidelity.DEFAULT_ALLOW, dsh_version="0.4.0-alpha.1")["mismatch"],
                [],
            )
            self.assertEqual(
                preset_fidelity.compare(prows, yml_04, preset_fidelity.DEFAULT_ALLOW)["mismatch"],
                [],
            )
            # Cross-mismatch: 0.3 overlay against 0.4.0-alpha.1 fails; 0.4 overlay against 0.3.0-rc.4 fails
            self.assertIn(
                "compaction-basic",
                [r for r, _ in preset_fidelity.compare(prows, yml_03, preset_fidelity.DEFAULT_ALLOW, dsh_version="0.4.0-alpha.1")["mismatch"]],
            )
            self.assertIn(
                "compaction-basic",
                [r for r, _ in preset_fidelity.compare(prows, yml_04, preset_fidelity.DEFAULT_ALLOW, dsh_version="0.3.0-rc.4")["mismatch"]],
            )

    def test_compaction_js_unrecognized_fails_closed(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o

        bad_scalar = {"id": "compaction-basic", "config": "JS:((c0)=>unknownDynamicConfig(c0))(ctx)"}
        with self.assertRaises(ValueError):
            preset_fidelity.row_config(bad_scalar)
        with self.assertRaises(ValueError):
            p2o.translate_preset({"compaction-basic": bad_scalar})

        bad_dict_val = {
            "id": "compaction-basic",
            "config": {
                "thresholdRatio": "JS:((c0)=>mysteryRatio(c0))(ctx)",
                "retainTokens": 20000,
                "auto": True,
            },
        }
        with self.assertRaises(ValueError):
            preset_fidelity.row_config(bad_dict_val)

        bad_dict_key = {
            "id": "compaction-basic",
            "config": {
                "unknownDynamicKey": "JS:((c0)=>{return 1})(ctx)",
            },
        }
        with self.assertRaises(ValueError):
            preset_fidelity.row_config(bad_dict_key)

    def test_preset_to_overlay_key_scoped_allow_and_clean_comments(self):
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o
        prows = {
            "tool-web": {"id": "tool-web", "config": {"fetch": True}},
            "skill-filesystem": {
                "id": "skill-filesystem",
                "config": {"customSkillDirs": ["~/my-skills"], "maxSkills": 7},
            },
            "tool-presentation": {"id": "tool-presentation", "config": {"mode": "ptc"}},
        }
        rows, _expect, skipped = p2o.translate_preset(prows)
        yml = p2o.render_yaml("demo-allow", "demo.patch.yml", rows, skipped)

        # Whole-row allow (tool-web) skipped with clean reason (no raw Python dict repr)
        self.assertFalse(any(r["id"] == "tool-web" for r in rows))
        self.assertNotIn("{'reason'", yml)
        self.assertNotIn("{'keys'", yml)
        self.assertIn("tool-web: 由实验控制条件管理：", yml)

        # Key-scoped allow (skill-filesystem) strips customSkillDirs but preserves maxSkills!
        sf_row = next(r for r in rows if r["id"] == "skill-filesystem")
        self.assertEqual(sf_row["config"], {"maxSkills": 7})
        # Original prows was NOT mutated
        self.assertIn("customSkillDirs", prows["skill-filesystem"]["config"])
        # Round-trip fidelity check (with common.patch.yml's tool-web: disabled: true) aligns cleanly
        dump = yml + "- id: tool-web\n  disabled: true\n"
        buckets = preset_fidelity.compare(prows, dump, preset_fidelity.DEFAULT_ALLOW)
        self.assertEqual(buckets["mismatch"], [])
        self.assertIn("skill-filesystem", [r for r, _ in buckets["allowed"]])
        self.assertIn("tool-web", [r for r, _ in buckets["allowed"]])

    def test_fidelity_allow_policy_versions_02_03_04_and_reject_unknown(self):
        self.assertEqual(preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "dsh 0.2.2-rc.5")["id"], "dsh-0.2.2-rc")
        self.assertEqual(preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "dsh 0.3.0-rc.4")["id"], "dsh-0.3.x")
        self.assertEqual(preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "dsh 0.4.0-alpha.1")["id"], "dsh-0.4.x")
        with self.assertRaises(preset_fidelity.PolicyError):
            preset_fidelity.load_policy(preset_fidelity.ALLOW_FILE, "dsh 9.9.9")

    def test_preset_to_overlay_version_policy_and_disabled_tool_presentation(self):
        import yaml
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        import preset_to_overlay as p2o

        # 1. Unknown dsh_version fails closed via pf.load_policy(pf.ALLOW_FILE, dsh_version)
        with self.assertRaises(preset_fidelity.PolicyError):
            p2o.translate_preset({}, dsh_version="9.9.9")

        # 2. Version-matched policy (not hardcoded latest module constants) controls web_only, allow, and persona prefix
        custom_allow = {
            "schema": 1,
            "sections": [
                {
                    "id": "dsh-0.2.2",
                    "versions": ["0.2.2"],
                    "factory_persona_prefix": "OLD PREFIX",
                    "web_only": ["old-web-only"],
                    "allow": {"old-allowed": {"reason": "old allow reason", "until": "0.3.0"}},
                    "absent_allow": {},
                },
                {
                    "id": "dsh-0.4.x",
                    "versions": ["0.4.*"],
                    "factory_persona_prefix": "NEW PREFIX",
                    "web_only": ["new-web-only"],
                    "allow": {"new-allowed": {"reason": "new allow reason", "until": "0.5.0"}},
                    "absent_allow": {},
                },
            ],
        }
        prows = {
            "old-web-only": {"id": "old-web-only", "config": {"x": 1}},
            "old-allowed": {"id": "old-allowed", "config": {"y": 2}},
            "persona": {"id": "persona", "config": {"prefix": "OLD PREFIX", "suffix": "1. Rule one."}},
            "tool-presentation": {"id": "tool-presentation", "disabled": True, "config": {"mode": "ptc"}},
        }
        with tempfile.TemporaryDirectory() as td:
            allow_path = os.path.join(td, "fidelity_allow.yml")
            with open(allow_path, "w", encoding="utf-8") as fh:
                yaml.safe_dump(custom_allow, fh, allow_unicode=True, sort_keys=False)
            orig_allow = preset_fidelity.ALLOW_FILE
            try:
                preset_fidelity.ALLOW_FILE = allow_path
                rows_old, expect_old, skipped_old = p2o.translate_preset(prows, dsh_version="0.2.2")
                # Under 0.2.2 policy: old-web-only & old-allowed are skipped, OLD PREFIX matches factory so omitted
                self.assertFalse(any(r["id"] in ("old-web-only", "old-allowed") for r in rows_old))
                self.assertIn("old-web-only", [r for r, _ in skipped_old])
                self.assertIn("old-allowed", [r for r, _ in skipped_old])
                sp_old = next(r for r in rows_old if r["id"] == "system-prompt")
                self.assertNotIn("personaPrefix", sp_old["config"])

                # Under 0.4.1 policy: old-web-only & old-allowed are NOT skipped, OLD PREFIX != NEW PREFIX so preserved
                rows_new, expect_new, _skipped_new = p2o.translate_preset(prows, dsh_version="0.4.1")
                self.assertTrue(any(r["id"] == "old-web-only" for r in rows_new))
                self.assertTrue(any(r["id"] == "old-allowed" for r in rows_new))
                sp_new = next(r for r in rows_new if r["id"] == "system-prompt")
                self.assertEqual(sp_new["config"]["personaPrefix"], "OLD PREFIX")

                # 3. Disabled tool-presentation must NOT switch expect/overlay to PTC (matches preset_fidelity.py:295)
                for rows, exp in ((rows_old, expect_old), (rows_new, expect_new)):
                    self.assertFalse(exp["ptc"])
                    self.assertIn("run_code", exp["toolsNone"])
                    self.assertFalse(any(r["id"] in ("tool-executor-native", "tool-executor-ptc") for r in rows))
            finally:
                preset_fidelity.ALLOW_FILE = orig_allow


class TestV13EventsExternalProvidersAndHtmlReport(unittest.TestCase):
    def test_events_tool_timing_pruning_rework_and_compaction(self):
        import events
        stream = [
            {"type": "tool/call", "seq": 10, "callId": "c1", "toolName": "fl_bash",
             "args": {"command": "cat logs/app.log"}, "time": "2026-12-01T10:00:00.000Z"},
            {"type": "tool/result", "seq": 11, "callId": "c1", "toolName": "fl_bash",
             "content": "head [... 19191 chars pruned; full output: spill/pruned/a1.txt ] tail",
             "time": "2026-12-01T10:00:00.250Z"},
            # Immediate re-read of the pruned target file within 4 calls -> rework!
            {"type": "tool/call", "seq": 12, "callId": "c2", "toolName": "read",
             "args": {"path": "logs/app.log"}, "time": "2026-12-01T10:00:01.000Z"},
            {"type": "tool/result", "seq": 13, "callId": "c2", "toolName": "read",
             "durationMs": 15.0, "content": "full text"},
            # Error call
            {"type": "tool/call", "seq": 14, "callId": "c3", "toolName": "pwsh",
             "args": {"command": "exit 1"}, "time": "2026-12-01T10:00:02.000Z"},
            {"type": "tool/result", "seq": 15, "callId": "c3", "toolName": "pwsh",
             "exitCode": 1, "time": "2026-12-01T10:00:02.500Z"},
            # Explicit compaction/prune on a new seq (with shadowedTokens) + spill file reread
            {"type": "tool/call", "seq": 20, "callId": "c4", "toolName": "grep",
             "args": {"path": "src/main.py"}, "time": "2026-12-01T10:00:03.000Z"},
            {"type": "tool/result", "seq": 21, "callId": "c4", "toolName": "grep",
             "durationMs": 30.0, "content": "long match"},
            {"type": "compaction/prune", "seq": 22, "data": {"shadowedSeqs": [21], "shadowedTokens": 3200}},
            # Real compaction start/summary/end + retry
            {"type": "llm/retry", "seq": 23, "data": {"delayMs": 500}},
            {"type": "compaction/start", "seq": 24, "time": "2026-12-01T10:00:10.000Z"},
            {"type": "compaction/summary", "seq": 25},
            {"type": "compaction/end", "seq": 26, "time": "2026-12-01T10:00:14.500Z"},
            {"type": "final", "usage": {"inputTokens": 100, "cacheReadTokens": 50, "outputTokens": 20, "totalTokens": 170}},
        ]
        s = events.analyze_events(stream)
        self.assertTrue(s["final"])
        self.assertEqual(s["ev_total"], 170)
        self.assertEqual(s["tool_calls_ev"], 4)
        self.assertEqual(s["tool_errors"], 1)
        self.assertAlmostEqual(s["tool_stats"]["fl_bash"]["dur_ms"], 250.0, places=1)
        self.assertAlmostEqual(s["tool_stats"]["read"]["dur_ms"], 15.0, places=1)
        self.assertAlmostEqual(s["tool_stats"]["pwsh"]["dur_ms"], 500.0, places=1)
        self.assertEqual(s["tool_stats"]["pwsh"]["errors"], 1)
        self.assertEqual(s["pruned_count"], 2)
        self.assertEqual(s["pruned_chars"], 19191)
        self.assertEqual(s["pruned_tokens"], 3200)
        self.assertEqual(s["reread_after_prune"], 1)
        self.assertEqual(s["compaction_events"], 1)
        self.assertAlmostEqual(s["compaction_dur_s"], 4.5, places=1)
        self.assertEqual(s["llm_retries"], 1)

        # Also test multi-frame .jsonl.zstd reading when stdlib compression.zstd is available
        try:
            from compression import zstd as _zstd
        except Exception:
            _zstd = None
        if _zstd is not None:
            with tempfile.TemporaryDirectory() as td:
                sdir = os.path.join(td, "session")
                os.makedirs(sdir)
                f1 = _zstd.compress((json.dumps(stream[0]) + "\n").encode("utf-8"))
                f2 = _zstd.compress((json.dumps(stream[1]) + "\n" + json.dumps(stream[2]) + "\n").encode("utf-8"))
                open(os.path.join(sdir, "session.v4.jsonl.zstd"), "wb").write(f1 + f2)
                rs = events.summarize_run(None, sdir)
                self.assertEqual(rs["tool_calls_ev"], 2)
                self.assertEqual(rs["pruned_count"], 1)
                self.assertEqual(rs["reread_after_prune"], 1)

    def test_external_suite_office_manifest_isolation_and_graders(self):
        import external_suite
        import leakcheck
        import prompting
        with tempfile.TemporaryDirectory() as td:
            suite_dir = os.path.join(td, "office_ext")
            tdir = os.path.join(suite_dir, "O99")
            os.makedirs(os.path.join(tdir, "inputs"))
            open(os.path.join(tdir, "inputs", "data.csv"), "w", encoding="utf-8").write("id,val\n1,10\n")
            open(os.path.join(tdir, "任务说明.md"), "w", encoding="utf-8").write(
                "输入在 inputs/，请输出到 deliverables/out.csv。\n"
            )
            json.dump({
                "task_id": "O99", "version": "5.0.0", "title": "演示",
                "outputs": {"out.csv": {"headers": ["id", "val"], "key": "id"}},
            }, open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))
            # Also put an input_manifest.json in task root that must NOT be copied to workdir
            open(os.path.join(tdir, "input_manifest.json"), "w", encoding="utf-8").write("{}")

            tasks = external_suite.load_tasks_from_dir(suite_dir)
            self.assertEqual(len(tasks), 1)
            t = tasks[0]
            self.assertEqual(t["task_id"], "O99")
            self.assertEqual(t["grader"], "office_structural")
            rendered = prompting.render(t)
            self.assertIn("deliverables/out.csv", rendered)

            # Stage workspace: ONLY inputs/ copied + deliverables/ & scratch/ created; no manifest files!
            wdir = os.path.join(td, "work")
            external_suite.stage_workspace(t, tdir, wdir)
            self.assertTrue(os.path.isfile(os.path.join(wdir, "inputs", "data.csv")))
            self.assertTrue(os.path.isdir(os.path.join(wdir, "deliverables")))
            self.assertTrue(os.path.isdir(os.path.join(wdir, "scratch")))
            self.assertFalse(os.path.exists(os.path.join(wdir, "task_manifest.json")))
            self.assertFalse(os.path.exists(os.path.join(wdir, "input_manifest.json")))
            self.assertEqual(leakcheck.check_task(tdir), [])

            # Structural grader: valid CSV passes; duplicate key fails; extra deliverable fails
            out_csv = os.path.join(wdir, "deliverables", "out.csv")
            open(out_csv, "w", encoding="utf-8").write("id,val\n1,10\n2,20\n")
            self.assertTrue(grade.grade(tdir, wdir)["pass"])

            open(out_csv, "w", encoding="utf-8").write("id,val\n1,10\n1,20\n")
            self.assertFalse(grade.grade(tdir, wdir)["pass"])

            open(out_csv, "w", encoding="utf-8").write("id,val\n1,10\n")
            open(os.path.join(wdir, "deliverables", "extra.txt"), "w", encoding="utf-8").write("x")
            self.assertFalse(grade.grade(tdir, wdir)["pass"])

            # External command grader supporting v5 (Q + valid), v5.5 (score_percent + exact), and native pass/frac
            v5_cmd = [sys.executable, "-c",
                      'import json,sys; json.dump({"task_id":"O99","Q":92.5,"valid":True,"issues":[]},open(sys.argv[1],"w"))', "{result_file}"]
            g_v5 = grade.grade(tdir, wdir, grader_cmd=v5_cmd)
            # 审计 G-08：清单没写 pass_q_min 时阈值按 100，Q=92.5 不再判通过（以前默认 0）
            self.assertFalse(g_v5["pass"])
            self.assertEqual(g_v5["detail"]["pass_q_min"], 100)
            self.assertAlmostEqual(g_v5["frac"], 0.925, places=4)

            v55_cmd = [sys.executable, "-c",
                       'import json,sys; json.dump({"task_id":"O99","score_percent":80.0,"exact":False,"matched_cells":8,"total_cells":10},open(sys.argv[1],"w"))', "{result_file}"]
            g_v55 = grade.grade(tdir, wdir, grader_cmd=v55_cmd)
            self.assertFalse(g_v55["pass"])
            self.assertAlmostEqual(g_v55["frac"], 0.80, places=4)

    def test_generic_provider_abstraction_and_key_isolation(self):
        import isolation
        import leakcheck
        with tempfile.TemporaryDirectory() as td:
            # OpenAI provider
            cfg_oai = {
                "llm_provider": "openai",
                "model": "gpt-4o",
                "upstream": "https://api.openai.com",
                "provider_config": {"api_key_env": "MY_OAI_KEY", "context_window": 128000, "max_tokens": 8192},
                "common_patches": [],
                "arms": {"std": {"patches": []}},
            }
            spec = isolation.provider_spec(cfg_oai)
            self.assertEqual(spec["protocol"], "openai")
            self.assertEqual(spec["api_key_env"], "MY_OAI_KEY")
            self.assertTrue(spec["inject_usage"])
            self.assertEqual(isolation.base_url(cfg_oai, 8701, False), "http://127.0.0.1:8701")
            patches = isolation.materialize_patches(cfg_oai, "std", td, "http://127.0.0.1:8701", td + "/s", td + "/t")
            txt = open(patches[-1], encoding="utf-8").read()
            self.assertIn("api: openai-completions", txt)
            self.assertIn("apiKeyEnv: MY_OAI_KEY", txt)
            self.assertIn("baseURL: http://127.0.0.1:8701/v1", txt)
            self.assertIn("contextWindow: 128000", txt)

            # Anthropic provider
            cfg_ant = {
                "llm_provider": "anthropic",
                "model": "claude-sonnet-4-20250514",
                "common_patches": [],
                "arms": {"std": {"patches": []}},
            }
            spec_a = isolation.provider_spec(cfg_ant)
            self.assertEqual(spec_a["protocol"], "anthropic")
            self.assertEqual(spec_a["pi_ai_api"], "anthropic-messages")
            self.assertFalse(spec_a["inject_usage"])
            patches_a = isolation.materialize_patches(cfg_ant, "std", td, "http://127.0.0.1:8702", td + "/s", td + "/t")
            txt_a = open(patches_a[-1], encoding="utf-8").read()
            self.assertIn("api: anthropic-messages", txt_a)
            self.assertIn("apiKeyEnv: ANTHROPIC_API_KEY", txt_a)

            # Key isolation + private truth env stripping
            old_env = {k: os.environ.get(k) for k in ("DEEPSEEK_API_KEY", "MY_OAI_KEY", "OFFICE_BENCH_PRIVATE", "DSHB_EXTERNAL_GRADER")}
            try:
                os.environ["DEEPSEEK_API_KEY"] = "sk-ds-secret"
                os.environ["MY_OAI_KEY"] = "sk-oai-secret"
                os.environ["OFFICE_BENCH_PRIVATE"] = "/secret/private/truth"
                os.environ["DSHB_EXTERNAL_GRADER"] = "python /secret/score.py"
                env = isolation.clean_env(cfg_oai, td, leakcheck.RX)
                self.assertEqual(env.get("MY_OAI_KEY"), "sk-oai-secret")
                self.assertNotIn("DEEPSEEK_API_KEY", env)
                self.assertNotIn("OFFICE_BENCH_PRIVATE", env)
                self.assertNotIn("DSHB_EXTERNAL_GRADER", env)
            finally:
                for k, v in old_env.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_html_report_self_contained_and_xss_safe(self):
        import html_report
        malicious = '</script><img src=x onerror=alert("xss")>'
        data = {
            "meta": {"bench_version": "1.3.0", "conf": 0.95, "margin": 5.0, "base": "std",
                     "currency": "¥", "route": "deepseek", "model": "deepseek-flash", "hosts": {"std": ["linux"], "ptc": ["linux"]},
                     "baseline_notes": [], "warnings": []},
            "health": [{"arm": "std", "ok": 2, "timeout": 0, "exit_nonzero": 0, "grader_error": 0, "leak_suspect": 0, "usage_missing": 0, "blocked": 0},
                       {"arm": "ptc", "ok": 2, "timeout": 0, "exit_nonzero": 0, "grader_error": 0, "leak_suspect": 0, "usage_missing": 0, "blocked": 0}],
            "overview": [{"arm": "std", "n": 2, "correct": 2, "acc_pct": 100.0, "hit_m": 0.1, "miss_m": 0.02, "out_m": 0.01, "cost": 0.12, "wall_h": 0.05, "tool_calls": 6, "requests": 4, "cost_per_correct": 0.06, "output_cost_pct": 66.0},
                         {"arm": "ptc", "n": 2, "correct": 1, "acc_pct": 50.0, "hit_m": 0.08, "miss_m": 0.01, "out_m": 0.008, "cost": 0.08, "wall_h": 0.03, "tool_calls": 2, "requests": 2, "cost_per_correct": 0.08, "output_cost_pct": 80.0}],
            "paired": [{"arm": "ptc", "n_items": 2, "n_clusters": 2, "delta_pp": -50.0, "item_ci": [-100.0, 0.0], "cluster_ci": [-100.0, 0.0],
                        "non_inferior": "未能证明", "mcnemar_b": 0, "mcnemar_c": 1, "mcnemar_p": 1.0,
                        "tok_ratio": 0.75, "tok_ci": [0.7, 0.8], "cost_ratio": 0.67, "cost_ci": [0.6, 0.7], "cost_nocache_ratio": 0.7, "wall_ratio": 0.6}],
            "diagnostics": {
                "std": {"turns_p50": 2, "turns_p90": 3, "tools_per_turn": 1.5, "first_p50": 5000, "peak_p50": 8000, "comp_n": 0, "has_api_timing": True, "local_h": 0.02,
                        "ev_tool_calls": 4, "ev_tool_dur_s": 0.4, "ev_tool_errors": 0, "pruned_count": 1, "reread_after_prune": 1, "reread_rate": 1.0, "real_comp_events": 0, "real_comp_dur_s": 0.0, "llm_retries": 0,
                        "tool_stats": {"read": {"calls": 4, "dur_s": 0.4, "avg_ms": 100.0, "errors": 0, "pruned": 1}}},
                "ptc": {"turns_p50": 1, "turns_p90": 1, "tools_per_turn": 1.0, "first_p50": 4500, "peak_p50": 6000, "comp_n": 0, "has_api_timing": True, "local_h": 0.01,
                        "ev_tool_calls": 2, "ev_tool_dur_s": 0.2, "ev_tool_errors": 0, "pruned_count": 0, "reread_after_prune": 0, "reread_rate": 0.0, "real_comp_events": 0, "real_comp_dur_s": 0.0, "llm_retries": 0,
                        "tool_stats": {"run_code": {"calls": 2, "dur_s": 0.2, "avg_ms": 100.0, "errors": 0, "pruned": 0}}},
            },
            "dimensions": [{"dimension": "编程", "arms": {"std": {"n": 2, "acc_pct": 100.0, "cost": 0.12}, "ptc": {"n": 2, "acc_pct": 50.0, "cost": 0.08}}}],
            "disagreements": {"ptc": {"n_common": 2, "rows": [
                {"arm": "ptc", "base": "std", "task_id": "code-repo-ledger-0", "cluster": "code-repo-ledger", "dimension": "编程",
                 "base_rate": 1.0, "base_ok": 1, "base_n": 1, "arm_rate": 0.0, "arm_ok": 0, "arm_n": 1, "delta_pp": -100.0,
                 "base_turns": 2.0, "arm_turns": 1.0, "base_peak": 8000, "arm_peak": 6000,
                 "base_pruned": 0, "arm_pruned": 0, "base_reread": 0, "arm_reread": 0, "base_comp": 0, "arm_comp": 0,
                 "fail_status": "ok", "fail_detail": {"got": malicious}, "why": malicious}
            ]}},
        }
        doc = html_report.render_html(data)
        self.assertIn('<meta name="color-scheme" content="light dark">', doc)
        self.assertIn('id="report-data"', doc)
        self.assertIn("setHTML", doc)
        self.assertNotIn("<script src=", doc)
        self.assertNotIn("<link ", doc)
        # Raw </script> and <img must be escaped inside the JSON data block!
        self.assertNotIn(malicious, doc)
        self.assertIn("\\u003c/script\\u003e", doc)

    def test_v13_audit_regressions(self):
        import events
        import isolation
        import yaml

        # 1) Python 3.9 ISO fractional digits + no double-count on attempt/retry + no numeric false rework
        self.assertIsNotNone(events._parse_ts("2026-12-01T10:00:00.5Z"))
        self.assertIsNotNone(events._parse_ts("2026-12-01T10:00:00.123456789Z"))
        s = events.analyze_events([
            {"type": "tool/call", "callId": "a1", "toolName": "bash", "args": {"command": "echo 0.25 127.0.0.1"}, "time": "2026-12-01T10:00:00.5Z"},
            {"type": "tool/result", "callId": "a1", "toolName": "bash", "content": "[... 9000 chars pruned]", "time": "2026-12-01T10:00:01.0Z"},
            {"type": "tool/call", "callId": "a2", "toolName": "bash", "args": {"command": "echo 0.25 127.0.0.1"}, "time": "2026-12-01T10:00:02.0Z"},
            {"type": "tool/result", "callId": "a2", "toolName": "bash", "content": "ok", "time": "2026-12-01T10:00:02.2Z"},
            {"type": "assistant/attempt", "data": {"finish": "error"}},
            {"type": "llm/retry", "data": {"delayMs": 500}},
            {"type": "compaction/start", "time": "2026-12-01T10:00:10.0Z"},
            {"type": "compaction/summary", "durationMs": 2000.0},
            {"type": "compaction/end", "durationMs": 2000.0, "time": "2026-12-01T10:00:12.0Z"},
        ])
        self.assertEqual(s["reread_after_prune"], 0)
        self.assertEqual(s["llm_retries"], 1)
        self.assertAlmostEqual(s["compaction_dur_s"], 2.0, places=2)

        # 2) YAML quoting for model IDs with colons (OpenRouter / Ollama)
        with tempfile.TemporaryDirectory() as td:
            cfg = {"llm_provider": "openai", "model": "qwen2.5:72b", "common_patches": [], "arms": {"std": {"patches": []}},
                   "provider_config": {"display_name": "Local: Ollama"}}
            patches = isolation.materialize_patches(cfg, "std", td, "http://127.0.0.1:8701", td + "/s", td + "/t")
            parsed = yaml.safe_load(open(patches[-1], encoding="utf-8").read())
            self.assertEqual(parsed[1]["config"]["model"], "qwen2.5:72b")
            self.assertEqual(parsed[0]["config"]["providers"]["openai-compat"]["displayName"], "Local: Ollama")

        # 3) External grader crash (rc=2) sets grader_error; non-CSV structural deliverable passes
        with tempfile.TemporaryDirectory() as td:
            tdir = os.path.join(td, "T1")
            rdir = os.path.join(td, "run")
            os.makedirs(os.path.join(tdir, "inputs"))
            os.makedirs(os.path.join(rdir, "deliverables"))
            open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("deliver summary.md")
            json.dump({"task_id": "T1", "outputs": {"summary.md": {}}},
                      open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))
            open(os.path.join(rdir, "deliverables", "summary.md"), "w", encoding="utf-8").write("# Done\n")
            self.assertTrue(grade.grade(tdir, rdir)["pass"])
            crash = grade.grade(tdir, rdir, grader_cmd=[sys.executable, "-c", "import sys; sys.exit(2)"])
            self.assertFalse(crash["pass"])
            self.assertIn("grader_error", crash["detail"])

        # 4) Scorecard fallback axis on external task IDs (O01..O02)
        sc = scorecard.compute({"std": {"O01": 1.0, "O02": 0.0}, "ptc": {"O01": 1.0, "O02": 1.0}}, {}, "std", n_boot=50)
        self.assertIn("外部套件", sc["axes"]["std"])
        self.assertAlmostEqual(sc["overall"]["ptc"], 100.0, places=2)


class TestExternalAuditV13Fixes(unittest.TestCase):
    def test_01_kill_eval_containers_only_kills_owned_containers(self):
        import isolation
        from unittest import mock

        isolation.OWNED_CONTAINERS.clear()
        killed = []
        with mock.patch("shutil.which", return_value="/usr/bin/docker"), \
             mock.patch.object(isolation, "docker_kill", side_effect=lambda rid: (killed.append(rid), isolation.unregister_container(rid))), \
             mock.patch("subprocess.run", side_effect=AssertionError("should not enumerate docker ps")):
            # No owned containers -> 0 kills, never touches wk-unrelated
            self.assertEqual(bench_mod._kill_eval_containers(), 0)
            self.assertEqual(killed, [])

            isolation.register_container("owned1234567")
            self.assertEqual(bench_mod._kill_eval_containers(), 1)
            self.assertEqual(killed, ["owned1234567"])
            self.assertEqual(isolation.owned_containers(), [])

    def test_02_docker_grading_refuses_silent_host_fallback_with_external_grader(self):
        import grade_runs
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tasks_dir = os.path.join(td, "tasks")
            tdir = os.path.join(tasks_dir, "O01")
            runs_dir = os.path.join(td, "runs")
            wdir = os.path.join(runs_dir, "_logs", "rid1", "work")
            os.makedirs(os.path.join(tdir, "inputs"))
            os.makedirs(os.path.join(wdir, "deliverables"))
            open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("test")
            json.dump({"task_id": "O01", "outputs": {"a.csv": {"headers": ["id"]}}},
                      open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))
            att = {"arm": "std", "task_id": "O01", "rep": 0, "rid": "rid1", "graded": True, "status": "ok"}
            sha = grade_runs.external_suite.task_fingerprint(grade_runs.external_suite.load_task_dir(tdir))
            with open(os.path.join(runs_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps(dict(att, task_sha=sha)) + "\n")

            with mock.patch.object(grade, "grade") as m_host, \
                 mock.patch.object(grade_runs, "_grade_in_docker") as m_docker:
                with self.assertRaises(ValueError):
                    grade_runs.grade_one(att, tasks_dir, runs_dir, use_docker=True, grader_cmd="echo ok")
                self.assertEqual(m_host.call_count, 0)
                self.assertEqual(m_docker.call_count, 0)

            # CLI also fails fast with rc=2
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run(
                [sys.executable, os.path.join(BENCH, "grade_runs.py"),
                 "--runs", runs_dir, "--tasks", tasks_dir, "--docker", "--grader-cmd", "echo ok"],
                capture_output=True, text=True, encoding="utf-8", env=env,
            )
            self.assertEqual(p.returncode, 2)

    def test_03_answers_pack_preserves_hidden_on_write_failure(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            hid = os.path.join(td, "T1", "hidden")
            os.makedirs(hid)
            ans = os.path.join(hid, "answer.json")
            open(ans, "w", encoding="utf-8").write('{"answer":"A"}')

            # Simulate failure at atomic replace: original hidden/ MUST survive and no .tmp left behind
            with mock.patch("os.replace", side_effect=OSError("simulated disk full")):
                with self.assertRaises(OSError):
                    answers.pack(td)
            self.assertTrue(os.path.isfile(ans))
            self.assertFalse(os.path.exists(os.path.join(td, answers.PACK)))
            self.assertEqual([f for f in os.listdir(td) if f.endswith(".tmp")], [])

            # Normal pack succeeds and removes hidden/ after verification
            answers.pack(td)
            self.assertTrue(os.path.isfile(os.path.join(td, answers.PACK)))
            self.assertFalse(os.path.exists(hid))

    def test_04_rehearse_refuses_nonempty_root_and_preserves_existing_files(self):
        mock_dir = os.path.join(BENCH, "mock")
        if mock_dir not in sys.path:
            sys.path.insert(0, mock_dir)
        import rehearse
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            keep = os.path.join(td, "important.txt")
            open(keep, "w", encoding="utf-8").write("do not delete")
            with mock.patch("shutil.rmtree", side_effect=AssertionError("must never rmtree existing root")):
                with self.assertRaises(SystemExit):
                    rehearse.prepare_root(td)
            self.assertTrue(os.path.isfile(keep))

            empty = os.path.join(td, "empty_dir")
            os.makedirs(empty)
            rpath, owned = rehearse.prepare_root(empty)
            self.assertEqual(os.path.abspath(rpath), os.path.abspath(empty))
            self.assertFalse(owned)

    def test_05_external_suite_change_triggers_rerun_via_task_sha(self):
        import external_suite
        import run_bench
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            suite_a = os.path.join(td, "suite_a")
            tdir = os.path.join(suite_a, "O01")
            os.makedirs(os.path.join(tdir, "inputs"))
            open(os.path.join(tdir, "inputs", "in.csv"), "w", encoding="utf-8").write("id\n1\n")
            open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("Prompt version ONE")
            json.dump({"task_id": "O01", "outputs": {"out.csv": {"headers": ["id"]}}},
                      open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))

            runs_dir = os.path.join(td, "runs")
            cfg = {
                "seed": 1, "isolation": "env", "grading": "manual", "stagger_arms": False,
                "work_root": os.path.join(td, "w"), "state_root": os.path.join(td, "st"),
                "dsh_home": os.path.join(td, "h"), "common_patches": [],
                "_experiment": {"id": "current", "model": "test-model"},
                "arms": {"std": {"profile": "p1", "patches": []}},
            }
            t1 = external_suite.load_task_dir(tdir)
            sha1 = external_suite.task_fingerprint(t1, tdir)
            os.makedirs(runs_dir)
            # Pre-seed an attempt with sha1 from the current experiment.
            open(os.path.join(runs_dir, "attempts_std_r0_p8701.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "O01", "task_sha": sha1, "rep": 0, "rid": "r1",
                            "graded": True, "status": "ok", "ts": 1.0,
                            "experiment": cfg["_experiment"]}) + "\n"
            )
            with mock.patch.object(run_bench, "resolve_dsh", return_value=["echo"]), \
                 mock.patch.object(run_bench, "tag"):
                # Same content -> skipped (0 runs)
                n_same = run_bench.run_slot(cfg, "std", [0], "all", suite_a, runs_dir, 8701, dry_run=True, log=lambda *_: None)
                self.assertEqual(n_same, 0)

                # Mutate prompt (same task_id + rep) -> fingerprint changes -> MUST run (1 run)
                open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("Prompt version TWO")
                n_changed = run_bench.run_slot(cfg, "std", [0], "all", suite_a, runs_dir, 8701, dry_run=True, log=lambda *_: None)
                self.assertEqual(n_changed, 1)

    def test_06_tokenless_http200_usage_marked_missing_not_zero_cost_ratio(self):
        with tempfile.TemporaryDirectory() as td:
            res_std = [{"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "s1", "dimension": "知识",
                        "status": "ok", "wall_s": 10.0, "graded": True, "pass": True, "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}}]
            res_ptc = [{"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "p1", "dimension": "知识",
                        "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "p1", "ts": 100.0, "host": "linux", "detail": {}}]
            # std has real tokens; ptc only logged HTTP 200 + dur_s with NO token fields!
            usage_std = [{"tag": "s1", "status": 200, "dur_s": 2.0, "input_tokens": 100, "output_tokens": 50}]
            usage_ptc = [{"tag": "p1", "status": 200, "dur_s": 1.5}]
            for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_r0.jsonl", res_ptc),
                             ("usage_std_r0.jsonl", usage_std), ("usage_ptc_r0.jsonl", usage_ptc)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")

            loaded = analyze.load(td, analyze.PRICE_DEFAULT)
            ptc_rec = loaded["ptc"][("know-mmlupro-1", 0)]
            self.assertTrue(ptc_rec["usage_missing"])
            self.assertEqual(ptc_rec["usage"]["requests"], 1)
            self.assertAlmostEqual(ptc_rec["usage"]["api_s"], 1.5, places=4)

            dg = analyze.diagnostics(loaded["ptc"])
            self.assertTrue(dg["has_api_timing"])
            self.assertAlmostEqual(dg["api_h"], 1.5 / 3600.0, places=6)

            out_json = os.path.join(td, "report.json")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                "--runs", td, "--base", "std", "--json-out", out_json],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            health_by_arm = {h["arm"]: h for h in rep["health"]}
            self.assertEqual(health_by_arm["ptc"]["usage_missing"], 1)
            self.assertIsNone(rep["paired"][0]["cost_ratio"])

    def test_07_pre_empty_filter_returns_error_and_empty_only_runs_zero(self):
        import run_bench
        import types
        from unittest import mock

        orig_cfg = bench_mod.cfg_load
        try:
            bench_mod.cfg_load = lambda: {"pre_repeats": 1, "arms": {"std": {"enabled": True, "proxy_port": 8701}}}
            args = types.SimpleNamespace(suite="plugin-stress", batch="base", slots=1, no_gate=False, sub_suite_dir=None, suite_dir=None)
            with mock.patch.object(bench_mod, "health_gate", side_effect=AssertionError("must fail before health_gate")), \
                 mock.patch.object(bench_mod, "run_slots", side_effect=AssertionError("must fail before run_slots")):
                self.assertEqual(bench_mod.cmd_pre(args), 2)
        finally:
            bench_mod.cfg_load = orig_cfg

        with tempfile.TemporaryDirectory() as td:
            cfg = {"seed": 1, "isolation": "env", "grading": "manual",
                   "work_root": td, "state_root": td, "dsh_home": td,
                   "arms": {"std": {"profile": "p1", "patches": []}}}
            with mock.patch.object(run_bench, "resolve_dsh", return_value=["echo"]):
                n = run_bench.run_slot(cfg, "std", [0], "all", os.path.join(ROOT, "tasks"), td, 8701, only=set(), dry_run=True)
                self.assertEqual(n, 0)

    def test_08_run_slots_propagates_auto_grading_failure(self):
        import run_bench
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            tasks_dir = os.path.join(td, "tasks")
            tdir = os.path.join(tasks_dir, "T1")
            os.makedirs(os.path.join(tdir, "workspace"))
            json.dump({"task_id": "T1", "role": "main", "dimension": "知识", "source": "self",
                       "grader": "exact_int", "prompt": "1+1"}, open(os.path.join(tdir, "task.json"), "w", encoding="utf-8"))
            import external_suite
            sha = external_suite.task_fingerprint(external_suite.load_task_dir(tdir), tdir)
            out_dir = os.path.join(td, "runs")
            os.makedirs(out_dir)
            open(os.path.join(out_dir, "attempts_std_r0_p8701.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "T1", "task_sha": sha, "rep": 0, "rid": "r1",
                            "graded": True, "status": "ok", "ts": 10.0, "experiment": {"id": "current"}}) + "\n"
            )
            cfg = {"isolation": "env", "grading": "after", "slot_shards": 1, "_experiment": {"id": "current"},
                   "arms": {"std": {"proxy_port": 8791}}}

            class DummyGate:
                paused_total = 0.0
                path = os.path.join(out_dir, "_gate.jsonl")
                def close(self): pass

            class DummySrv:
                dropped = 0
                def shutdown(self): pass
                def server_close(self): pass

            with mock.patch.object(bench_mod, "Gate", side_effect=AssertionError("0 pending must not build Gate")), \
                 mock.patch.object(bench_mod.usage_proxy, "start", side_effect=AssertionError("0 pending must not start proxy")), \
                 mock.patch.object(bench_mod, "grade_runs_dir", return_value=1) as grader:
                self.assertFalse(bench_mod.run_slots(cfg, [("std", [0])], "all", out_dir, tasks_dir=tasks_dir))
                grader.assert_called_once()

            # Even if grade_runs_dir returns 0 without producing results_*.jsonl, verification must fail!
            with mock.patch.object(bench_mod, "Gate", side_effect=AssertionError("0 pending must not build Gate")), \
                 mock.patch.object(bench_mod.usage_proxy, "start", side_effect=AssertionError("0 pending must not start proxy")), \
                 mock.patch.object(bench_mod, "grade_runs_dir", return_value=0):
                self.assertFalse(bench_mod.run_slots(cfg, [("std", [0])], "all", out_dir, tasks_dir=tasks_dir))

            with mock.patch.object(bench_mod, "Gate", side_effect=AssertionError("0 pending must not build Gate")), \
                 mock.patch.object(bench_mod.isolation, "docker_start_proxy", side_effect=AssertionError("0 pending must not start docker proxy")), \
                 mock.patch.object(bench_mod.isolation, "docker_stop_proxy") as stop_proxy, \
                 mock.patch.object(bench_mod, "grade_runs_dir", return_value=1) as grader:
                docker_cfg = dict(cfg, isolation="docker", _docker_image="image")
                self.assertFalse(bench_mod.run_slots(docker_cfg, [("std", [0])], "all", out_dir, tasks_dir=tasks_dir))
                self.assertTrue(grader.call_args.kwargs["use_docker"])
                self.assertEqual(grader.call_args.kwargs["image"], "image")
                stop_proxy.assert_not_called()

            # With an actual pending attempt (rep=1), docker proxy starts, stops, and grading failure still propagates.
            def write_rep1(*_args, **_kwargs):
                with open(os.path.join(out_dir, "attempts_std_r0_p8701.jsonl"), "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"arm": "std", "task_id": "T1", "task_sha": sha, "rep": 1, "rid": "r2",
                                         "graded": True, "status": "ok", "ts": 11.0, "experiment": {"id": "current"}}) + "\n")
                return 1

            with mock.patch.object(bench_mod, "Gate", return_value=DummyGate()), \
                 mock.patch.object(bench_mod.isolation, "docker_start_proxy", return_value="proxy"), \
                 mock.patch.object(bench_mod, "_docker_accounting", return_value=DummySrv()), \
                 mock.patch.object(bench_mod.isolation, "docker_stop_proxy") as stop_proxy, \
                 mock.patch.object(bench_mod, "port_free", return_value=True), \
                 mock.patch.object(bench_mod.time, "sleep"), \
                 mock.patch.object(run_bench, "run_slot", side_effect=write_rep1), \
                 mock.patch.object(bench_mod, "grade_runs_dir", return_value=1) as grader:
                docker_cfg = dict(cfg, isolation="docker", _docker_image="image")
                self.assertFalse(bench_mod.run_slots(docker_cfg, [("std", [0, 1])], "all", out_dir, tasks_dir=tasks_dir))
                self.assertTrue(grader.call_args.kwargs["use_docker"])
                self.assertEqual(grader.call_args.kwargs["image"], "image")
                stop_proxy.assert_called_once_with("proxy")

    def test_09_platform_filter_applied_before_dedupe_across_tools(self):
        import snapshot

        with tempfile.TemporaryDirectory() as td:
            # Windows run (ts=100) overwritten by later Linux run (ts=200) on the same (arm, task_id, rep)
            rows_std = [
                {"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "sw", "dimension": "知识",
                 "status": "ok", "wall_s": 5.0, "graded": True, "pass": True, "tag": "sw", "ts": 100.0, "host": "windows", "detail": {}},
                {"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "sl", "dimension": "知识",
                 "status": "ok", "wall_s": 5.0, "graded": True, "pass": False, "tag": "sl", "ts": 200.0, "host": "linux", "detail": {}},
            ]
            rows_ptc = [
                {"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "pw", "dimension": "知识",
                 "status": "ok", "wall_s": 5.0, "graded": True, "pass": True, "tag": "pw", "ts": 100.0, "host": "windows", "detail": {}},
                {"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "pl", "dimension": "知识",
                 "status": "ok", "wall_s": 5.0, "graded": True, "pass": False, "tag": "pl", "ts": 200.0, "host": "linux", "detail": {}},
            ]
            for fn, rows in (("results_std_r0.jsonl", rows_std), ("results_ptc_r0.jsonl", rows_ptc)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r, ensure_ascii=False) + "\n")

            win = analyze.load(td, analyze.PRICE_DEFAULT, platform="windows")
            self.assertEqual(win["std"][("know-mmlupro-1", 0)]["rid"], "sw")
            self.assertEqual(win["ptc"][("know-mmlupro-1", 0)]["rid"], "pw")

            snap_p = os.path.join(td, "win.snap.json")
            snap = snapshot.export_snapshot(td, "std", snap_p, platform="windows")
            self.assertEqual(snap["n_records"], 1)
            self.assertEqual(snap["records"][0]["rid"], "sw")

            out_json = os.path.join(td, "win_rep.json")
            sc_out = os.path.join(td, "win_sc")
            env = dict(os.environ, PYTHONUTF8="1")
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                 "--runs", td, "--base", "std", "--platform", "windows", "--json-out", out_json],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            self.assertEqual(rep["paired"][0]["n_items"], 1)

            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "scorecard.py"),
                                 "--runs", td, "--base", "std", "--platform", "windows", "--out", sc_out],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            sc = json.load(open(sc_out + ".json", encoding="utf-8"))
            self.assertEqual(sc["result"]["overall"]["std"], 100.0)

    def test_10_stage_summary_ignores_historical_unrelated_ok_records(self):
        with tempfile.TemporaryDirectory() as td:
            tasks_dir = os.path.join(td, "tasks")
            for tid in ("T_PLAN", "T_HIST"):
                os.makedirs(os.path.join(tasks_dir, tid, "workspace"))
                json.dump({"task_id": tid, "role": "main", "dimension": "知识", "source": "self",
                           "grader": "exact_int", "prompt": tid}, open(os.path.join(tasks_dir, tid, "task.json"), "w", encoding="utf-8"))
            import external_suite
            sha_plan = external_suite.task_fingerprint(external_suite.load_task_dir(os.path.join(tasks_dir, "T_PLAN")), os.path.join(tasks_dir, "T_PLAN"))
            sha_hist = external_suite.task_fingerprint(external_suite.load_task_dir(os.path.join(tasks_dir, "T_HIST")), os.path.join(tasks_dir, "T_HIST"))
            out_dir = os.path.join(td, "runs")
            os.makedirs(out_dir)
            with open(os.path.join(out_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8") as f:
                # Historical OK on unrelated task + an unfinished (interrupted) run on the single planned task
                # （审计 R-07：timeout 是有效失败样本、算完成，所以这里用没跑完的 interrupted 来验“历史 ok 不充数”）
                f.write(json.dumps({"arm": "std", "task_id": "T_HIST", "task_sha": sha_hist, "rep": 0, "rid": "h1", "status": "ok", "graded": True, "ts": 1.0}) + "\n")
                f.write(json.dumps({"arm": "std", "task_id": "T_PLAN", "task_sha": sha_plan, "rep": 0, "rid": "p1", "status": "interrupted", "graded": False, "ts": 2.0}) + "\n")

            ok = bench_mod.stage_summary({}, [("std", [0])], out_dir, only={"T_PLAN"}, split="all", tasks_dir=tasks_dir)
            self.assertFalse(ok)

    def test_11_external_regrade_workflow_and_readme_doc(self):
        readme = open(os.path.join(ROOT, "README.md"), encoding="utf-8").read()
        self.assertIn("--regrade --suite-dir", readme)

        with tempfile.TemporaryDirectory() as td:
            suite_dir = os.path.join(td, "ext")
            tdir = os.path.join(suite_dir, "O01")
            runs_dir = os.path.join(td, "runs")
            wdir = os.path.join(runs_dir, "_logs", "rid1", "work")
            os.makedirs(os.path.join(tdir, "inputs"))
            os.makedirs(os.path.join(wdir, "deliverables"))
            open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("deliver out.csv")
            json.dump({"task_id": "O01", "outputs": {"out.csv": {"headers": ["id"], "key": "id"}}},
                      open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))
            open(os.path.join(wdir, "deliverables", "out.csv"), "w", encoding="utf-8").write("id\n1\n")
            import external_suite
            t_loaded = external_suite.load_task_dir(tdir)
            sha = external_suite.task_fingerprint(t_loaded, tdir)
            open(os.path.join(runs_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "O01", "task_sha": sha, "rep": 0, "rid": "rid1", "graded": True, "status": "ok", "ts": 1.0}) + "\n"
            )
            env = dict(os.environ, PYTHONUTF8="1")
            # 1) Initial structural grade
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", suite_dir],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            r1 = json.loads(open(os.path.join(runs_dir, "results_std_r0.jsonl"), encoding="utf-8").read().strip())
            self.assertEqual(r1["detail"].get("mode"), "structural_only")

            # 2) Regrade with external grader cmd actually replaces structural score with external score
            ext_cmd = json.dumps([sys.executable, "-c", 'import json,sys; json.dump({"task_id":"O01","Q":88.0,"valid":True},open(sys.argv[1],"w"))', "{result_file}"])
            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"),
                                 "--runs", runs_dir, "--tasks", suite_dir, "--regrade", "--grader-cmd", ext_cmd],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            r2 = json.loads(open(os.path.join(runs_dir, "results_std_r0.jsonl"), encoding="utf-8").read().strip())
            self.assertEqual(r2["detail"].get("schema"), "office_v5")
            self.assertAlmostEqual(r2["frac"], 0.88, places=4)


class TestExternalAuditRound2Fixes(unittest.TestCase):
    def test_01_regrade_scopes_by_suite_task_sha_and_legacy_policy(self):
        import external_suite
        import grade_runs

        with tempfile.TemporaryDirectory() as td:
            suite_a = os.path.join(td, "suite_a")
            suite_b = os.path.join(td, "suite_b")
            for sdir, ans in ((suite_a, 1), (suite_b, 2)):
                tdir = os.path.join(sdir, "q")
                os.makedirs(os.path.join(tdir, "workspace"))
                os.makedirs(os.path.join(tdir, "hidden"))
                json.dump({"task_id": "q", "role": "main", "dimension": "知识", "source": "ext",
                           "grader": "exact_int", "prompt": f"Reply with {ans}"},
                          open(os.path.join(tdir, "task.json"), "w", encoding="utf-8"))
                json.dump({"answer": ans}, open(os.path.join(tdir, "hidden", "answer.json"), "w", encoding="utf-8"))

            sha_a = external_suite.task_fingerprint(external_suite.load_task_dir(os.path.join(suite_a, "q")), os.path.join(suite_a, "q"))
            sha_b = external_suite.task_fingerprint(external_suite.load_task_dir(os.path.join(suite_b, "q")), os.path.join(suite_b, "q"))
            self.assertNotEqual(sha_a, sha_b)

            runs_dir = os.path.join(td, "runs")
            w_a = os.path.join(runs_dir, "_logs", "rid_a", "work")
            os.makedirs(w_a)
            open(os.path.join(w_a, "ANSWER.txt"), "w", encoding="utf-8").write("1\n")
            att_a = {"arm": "std", "task_id": "q", "task_sha": sha_a, "rep": 0, "rid": "rid_a", "graded": True, "status": "ok", "ts": 1.0}
            open(os.path.join(runs_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8").write(json.dumps(att_a) + "\n")

            env = dict(os.environ, PYTHONUTF8="1")
            # 1) Grade against Suite A -> PASS
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", suite_a],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            r1 = json.loads(open(os.path.join(runs_dir, "results_std_r0.jsonl"), encoding="utf-8").read().strip())
            self.assertTrue(r1["pass"])
            self.assertEqual(r1["task_sha"], sha_a)

            # 2) Regrade against Suite B -> MUST leave Suite A's historical result untouched!
            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", suite_b, "--regrade"],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            r2 = json.loads(open(os.path.join(runs_dir, "results_std_r0.jsonl"), encoding="utf-8").read().strip())
            self.assertTrue(r2["pass"])
            self.assertEqual(r2["task_sha"], sha_a)
            self.assertEqual([d for d in os.listdir(runs_dir) if d.startswith("_regrade_backup_")], [])

            # 3) Direct grade_one call with mismatched task_sha also refuses
            with self.assertRaises(ValueError):
                grade_runs.grade_one(att_a, suite_b, runs_dir)

            # 4) Legacy unhashed record on external suite: skipped by default (auto), included with --legacy-unhashed include
            w_leg = os.path.join(runs_dir, "_logs", "rid_leg", "work")
            os.makedirs(w_leg)
            open(os.path.join(w_leg, "ANSWER.txt"), "w", encoding="utf-8").write("2\n")
            att_leg = {"arm": "std", "task_id": "q", "rep": 1, "rid": "rid_leg", "graded": True, "status": "ok", "ts": 2.0}
            with open(os.path.join(runs_dir, "attempts_std_r0.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps(att_leg) + "\n")
            p3 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", suite_b],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p3.returncode, 0, p3.stderr)
            self.assertFalse(os.path.exists(os.path.join(runs_dir, "results_std_r1.jsonl")))
            self.assertIn("--legacy-unhashed include", p3.stdout)

            p4 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"),
                                 "--runs", runs_dir, "--tasks", suite_b, "--legacy-unhashed", "include"],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p4.returncode, 0, p4.stderr)
            r_leg = json.loads(open(os.path.join(runs_dir, "results_std_r1.jsonl"), encoding="utf-8").read().strip())
            self.assertTrue(r_leg["pass"])
            # Suite A's r0 result is STILL untouched
            r_a_still = json.loads(open(os.path.join(runs_dir, "results_std_r0.jsonl"), encoding="utf-8").read().strip())
            self.assertTrue(r_a_still["pass"])
            self.assertEqual(r_a_still["task_sha"], sha_a)

    def test_02_report_scorecard_snapshot_do_not_pair_mismatched_task_sha(self):
        import shutil
        import snapshot as snap_mod

        with tempfile.TemporaryDirectory() as td:
            res_std = [{"arm": "std", "task_id": "q", "task_sha": "sha_version_aaaa", "rep": 0, "rid": "s1",
                        "dimension": "知识", "status": "ok", "wall_s": 5.0, "graded": True, "pass": True,
                        "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}}]
            res_ptc = [{"arm": "ptc", "task_id": "q", "task_sha": "sha_version_bbbb", "rep": 0, "rid": "p1",
                        "dimension": "知识", "status": "ok", "wall_s": 5.0, "graded": True, "pass": False,
                        "tag": "p1", "ts": 100.0, "host": "linux", "detail": {}}]
            u_std = [{"tag": "s1", "status": 200, "dur_s": 1.0, "input_tokens": 100, "output_tokens": 50}]
            u_ptc = [{"tag": "p1", "status": 200, "dur_s": 1.0, "input_tokens": 100, "output_tokens": 50}]
            for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_r0.jsonl", res_ptc),
                             ("usage_std_r0.jsonl", u_std), ("usage_ptc_r0.jsonl", u_ptc)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r) + "\n")

            out_md = os.path.join(td, "report.md")
            out_json = os.path.join(td, "report.json")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                "--runs", td, "--base", "std", "--out", out_md, "--json-out", out_json],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            md = open(out_md, encoding="utf-8").read()
            self.assertEqual(rep["paired"], [])
            self.assertEqual(rep["missing"][0]["common"], 0)
            self.assertEqual(rep["disagreements"]["ptc"]["n_common"], 0)
            self.assertEqual(len(rep["sha_mismatches"]), 1)
            self.assertEqual(rep["sha_mismatches"][0]["task_id"], "q")
            self.assertTrue(any("task_sha" in w for w in rep["meta"]["warnings"]))
            self.assertIn("task_sha", md)

            # Scorecard also refuses to pair mismatched versions (exits 1)
            sc_out = os.path.join(td, "sc")
            ps = subprocess.run([sys.executable, os.path.join(BENCH, "scorecard.py"),
                                 "--runs", td, "--base", "std", "--out", sc_out],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(ps.returncode, 1)

            # Snapshot preserves per-record task_sha and still refuses cross-version pairing via --baseline
            snap_path = os.path.join(td, "std_snap.json")
            snap = snap_mod.export_snapshot(td, "std", snap_path)
            self.assertEqual(snap["records"][0]["task_sha"], "sha_version_aaaa")
            runs_ptc_only = os.path.join(td, "ptc_only")
            os.makedirs(runs_ptc_only)
            shutil.copy(os.path.join(td, "results_ptc_r0.jsonl"), os.path.join(runs_ptc_only, "results_ptc_r0.jsonl"))
            shutil.copy(os.path.join(td, "usage_ptc_r0.jsonl"), os.path.join(runs_ptc_only, "usage_ptc_r0.jsonl"))
            out_json2 = os.path.join(td, "report2.json")
            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                 "--runs", runs_ptc_only, "--baseline", snap_path, "--base", "std", "--json-out", out_json2],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            rep2 = json.load(open(out_json2, encoding="utf-8"))
            self.assertEqual(rep2["paired"], [])
            self.assertEqual(len(rep2["sha_mismatches"]), 1)

            # Multi-version dedupe inside load(): two different task_shas for same (arm, tid, rep) do not clobber VERSIONED
            with open(os.path.join(td, "results_std_r0.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"arm": "std", "task_id": "q", "task_sha": "sha_version_bbbb", "rep": 0, "rid": "s2",
                                    "dimension": "知识", "status": "ok", "wall_s": 5.0, "graded": True, "pass": False,
                                    "tag": "s1", "ts": 200.0, "host": "linux", "detail": {}}) + "\n")
            analyze.load(td, analyze.PRICE_DEFAULT)
            self.assertIn(("q", "sha_version_aaaa", 0), analyze.VERSIONED["std"])
            self.assertIn(("q", "sha_version_bbbb", 0), analyze.VERSIONED["std"])

    def test_03_answers_pack_retry_after_interrupted_cleanup_keeps_all_answers(self):
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            hid = os.path.join(td, "T1", "hidden")
            os.makedirs(hid)
            open(os.path.join(hid, "a.json"), "w", encoding="utf-8").write('{"a":1}')
            open(os.path.join(hid, "b.json"), "w", encoding="utf-8").write('{"b":2}')

            # Simulate crash inside shutil.rmtree after deleting only one file
            def partial_rmtree(path, *args, **kwargs):
                for root, _, files in os.walk(path):
                    if files:
                        os.unlink(os.path.join(root, files[0]))
                        break
                raise OSError("simulated cleanup interruption")

            with mock.patch("shutil.rmtree", side_effect=partial_rmtree):
                with self.assertRaises(OSError):
                    answers.pack(td)

            # Original hidden/ was atomically moved away before rmtree, and archive has both entries
            self.assertFalse(os.path.exists(hid))
            z1 = answers._load(td)
            self.assertEqual(sorted(z1.namelist()), ["T1/a.json", "T1/b.json"])

            # Normal retry cleans up .answers_cleanup/ and preserves BOTH entries in _answers.bin
            answers.pack(td)
            self.assertFalse(os.path.exists(os.path.join(td, answers.CLEANUP_DIR)))
            z2 = answers._load(td)
            self.assertEqual(sorted(z2.namelist()), ["T1/a.json", "T1/b.json"])

            # Subsequent intentional user edit in T1/hidden/ IS recognized as a new edit
            os.makedirs(hid)
            open(os.path.join(hid, "c.json"), "w", encoding="utf-8").write('{"c":3}')
            answers.pack(td)
            z3 = answers._load(td)
            self.assertEqual(sorted(z3.namelist()), ["T1/c.json"])

    def test_04_empty_stage1_only_fails_before_gate_and_scheduler(self):
        import types
        from unittest import mock

        # 1) CLI rejects bare `--only` with exit code 2 (argparse requires >= 1 task id)
        env = dict(os.environ, PYTHONUTF8="1")
        p = subprocess.run(
            [sys.executable, os.path.join(BENCH, "bench.py"),
             "--config", os.path.join(ROOT, "config.example.json"), "stage1", "--only"],
            capture_output=True, text=True, encoding="utf-8", env=env,
        )
        self.assertEqual(p.returncode, 2)

        # 2) Direct cmd_stage call with empty list `only=[]` also refuses before health_gate / run_slots
        cfg = json.load(open(os.path.join(ROOT, "config.example.json"), encoding="utf-8"))
        args = types.SimpleNamespace(only=[], suite=None, batch=None, sub_suite_dir=None, suite_dir=None, no_gate=False)
        with mock.patch.object(bench_mod, "cfg_load", return_value=cfg), \
             mock.patch.object(bench_mod, "health_gate", side_effect=AssertionError("health_gate must not run")), \
             mock.patch.object(bench_mod, "run_slots", side_effect=AssertionError("run_slots must not run")):
            rc = bench_mod.cmd_stage(args, "stage1")
        self.assertEqual(rc, 2)

    def test_05_overview_and_html_pareto_handle_missing_and_partial_usage(self):
        import html_report

        with tempfile.TemporaryDirectory() as td:
            res_std = [
                {"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "s1", "dimension": "知识",
                 "status": "ok", "wall_s": 10.0, "graded": True, "pass": True, "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}},
                {"arm": "std", "task_id": "know-mmlupro-2", "rep": 0, "rid": "s2", "dimension": "知识",
                 "status": "ok", "wall_s": 10.0, "graded": True, "pass": True, "tag": "s2", "ts": 100.0, "host": "linux", "detail": {}},
            ]
            # ptc_none: completely missing token usage (HTTP 200 + dur_s only)
            res_none = [
                {"arm": "ptc_none", "task_id": "know-mmlupro-1", "rep": 0, "rid": "n1", "dimension": "知识",
                 "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "n1", "ts": 100.0, "host": "linux", "detail": {}},
                {"arm": "ptc_none", "task_id": "know-mmlupro-2", "rep": 0, "rid": "n2", "dimension": "知识",
                 "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "n2", "ts": 100.0, "host": "linux", "detail": {}},
            ]
            # ptc_part: 1 of 2 runs has full usage (and passed), 1 run is missing usage (and also passed)
            res_part = [
                {"arm": "ptc_part", "task_id": "know-mmlupro-1", "rep": 0, "rid": "p1", "dimension": "知识",
                 "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "p1", "ts": 100.0, "host": "linux", "detail": {}},
                {"arm": "ptc_part", "task_id": "know-mmlupro-2", "rep": 0, "rid": "p2", "dimension": "知识",
                 "status": "ok", "wall_s": 8.0, "graded": True, "pass": True, "tag": "p2", "ts": 100.0, "host": "linux", "detail": {}},
            ]
            usage_rows = [
                {"tag": "s1", "status": 200, "dur_s": 2.0, "input_tokens": 1_000_000, "output_tokens": 1_000_000},
                {"tag": "s2", "status": 200, "dur_s": 2.0, "input_tokens": 1_000_000, "output_tokens": 1_000_000},
                {"tag": "n1", "status": 200, "dur_s": 1.5},
                {"tag": "n2", "status": 200, "dur_s": 1.5},
                {"tag": "p1", "status": 200, "dur_s": 1.5, "input_tokens": 1_000_000, "output_tokens": 1_000_000},
                {"tag": "p2", "status": 200, "dur_s": 1.5},
            ]
            for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_none_r0.jsonl", res_none),
                             ("results_ptc_part_r0.jsonl", res_part), ("usage_all.jsonl", usage_rows)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r) + "\n")

            out_md = os.path.join(td, "report.md")
            out_json = os.path.join(td, "report.json")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                "--runs", td, "--base", "std", "--out", out_md, "--json-out", out_json],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            md = open(out_md, encoding="utf-8").read()
            ov = {o["arm"]: o for o in rep["overview"]}

            # Completely missing arm -> null cost & cost_per_correct (NOT 0.0!)
            self.assertIsNone(ov["ptc_none"]["cost"])
            self.assertIsNone(ov["ptc_none"]["cost_per_correct"])
            self.assertEqual(ov["ptc_none"]["usage_ok"], 0)
            self.assertEqual(ov["ptc_none"]["usage_missing"], 2)
            self.assertIsNone(rep["dimensions"][0]["arms"]["ptc_none"]["cost"])

            # Partially missing arm -> known subtotal with coverage flag and covered-only denominator!
            self.assertTrue(ov["ptc_part"]["cost_partial"])
            self.assertEqual(ov["ptc_part"]["usage_ok"], 1)
            self.assertAlmostEqual(ov["ptc_part"]["cost"], 10.0, places=4)
            # Only 1 correct run has usage -> cost_per_correct = 10.0 / 1 = 10.0 (NOT 10.0 / 2 = 5.0!)
            self.assertAlmostEqual(ov["ptc_part"]["cost_per_correct"], 10.0, places=4)
            self.assertIn("已知 1/2", md)

            # HTML report renders valid JS and skips null-cost points on Pareto cost chart
            doc = html_report.render_html(rep)
            self.assertIn("已跳过缺完整记账臂", doc)
            self.assertIn("plotPts", doc)

    def test_06_partial_token_fields_missing_output_marked_missing_not_fake_ratio(self):
        # Unit check on protocol combinations (explicit 0 valid, missing either side invalid)
        self.assertIsNotNone(analyze.parse_usage_tokens({"input_tokens": 1000, "output_tokens": 0}))
        self.assertIsNotNone(analyze.parse_usage_tokens({"prompt_tokens": 1000, "completion_tokens": 0}))
        self.assertIsNotNone(analyze.parse_usage_tokens({"prompt_cache_hit_tokens": 500, "prompt_cache_miss_tokens": 500, "completion_tokens": 10}))
        self.assertIsNone(analyze.parse_usage_tokens({"input_tokens": 1_000_000}))
        self.assertIsNone(analyze.parse_usage_tokens({"output_tokens": 1_000_000}))
        self.assertIsNone(analyze.parse_usage_tokens({"prompt_tokens": 1_000_000}))
        self.assertIsNone(analyze.parse_usage_tokens({"prompt_cache_hit_tokens": 500, "completion_tokens": 10}))

        with tempfile.TemporaryDirectory() as td:
            res_std = [{"arm": "std", "task_id": "know-mmlupro-1", "rep": 0, "rid": "s1", "dimension": "知识",
                        "status": "ok", "wall_s": 10.0, "graded": True, "pass": True, "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}}]
            res_ptc = [{"arm": "ptc", "task_id": "know-mmlupro-1", "rep": 0, "rid": "p1", "dimension": "知识",
                        "status": "ok", "wall_s": 9.0, "graded": True, "pass": True, "tag": "p1", "ts": 100.0, "host": "linux", "detail": {}}]
            usage_std = [{"tag": "s1", "status": 200, "dur_s": 2.0, "tool_calls": 1, "input_tokens": 1_000_000, "output_tokens": 1_000_000}]
            # Only input_tokens present, output_tokens missing!
            usage_ptc = [{"tag": "p1", "status": 200, "dur_s": 3.0, "tool_calls": 2, "input_tokens": 1_000_000}]
            for fn, rows in (("results_std_r0.jsonl", res_std), ("results_ptc_r0.jsonl", res_ptc),
                             ("usage_std_r0.jsonl", usage_std), ("usage_ptc_r0.jsonl", usage_ptc)):
                with open(os.path.join(td, fn), "w", encoding="utf-8") as f:
                    for r in rows:
                        f.write(json.dumps(r) + "\n")

            loaded = analyze.load(td, analyze.PRICE_DEFAULT)
            p_rec = loaded["ptc"][("know-mmlupro-1", 0)]
            self.assertTrue(p_rec["usage_missing"])
            self.assertEqual(p_rec["usage"]["requests"], 1)
            self.assertAlmostEqual(p_rec["usage"]["api_s"], 3.0, places=4)
            self.assertEqual(p_rec["usage"]["tool_calls"], 2)

            out_json = os.path.join(td, "report.json")
            env = dict(os.environ, PYTHONUTF8="1")
            p = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                "--runs", td, "--base", "std", "--json-out", out_json],
                               capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            health = {h["arm"]: h for h in rep["health"]}
            ov = {o["arm"]: o for o in rep["overview"]}
            self.assertEqual(health["ptc"]["usage_missing"], 1)
            self.assertIsNone(rep["paired"][0]["cost_ratio"])
            self.assertIsNone(ov["ptc"]["cost"])

    def test_07_work_missing_is_infrastructure_error_and_recoverable(self):
        import external_suite

        with tempfile.TemporaryDirectory() as td:
            tasks_dir = os.path.join(td, "tasks")
            tdir = os.path.join(tasks_dir, "q1")
            os.makedirs(os.path.join(tdir, "workspace"))
            os.makedirs(os.path.join(tdir, "hidden"))
            json.dump({"task_id": "q1", "role": "main", "dimension": "知识", "source": "ext",
                       "grader": "exact_int", "prompt": "reply 42"},
                      open(os.path.join(tdir, "task.json"), "w", encoding="utf-8"))
            json.dump({"answer": 42}, open(os.path.join(tdir, "hidden", "answer.json"), "w", encoding="utf-8"))
            sha = external_suite.task_fingerprint(external_suite.load_task_dir(tdir), tdir)

            runs_dir = os.path.join(td, "runs")
            os.makedirs(runs_dir)
            att = {"arm": "std", "task_id": "q1", "task_sha": sha, "rep": 0, "rid": "rid_miss",
                   "graded": True, "status": "ok", "ts": 1.0}
            open(os.path.join(runs_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8").write(json.dumps(att) + "\n")

            env = dict(os.environ, PYTHONUTF8="1")
            # 1) Missing _logs/rid_miss/work -> grade_runs exits non-zero (1) and writes grader_error=work_missing
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", tasks_dir],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 1)
            res_fp = os.path.join(runs_dir, "results_std_r0.jsonl")
            r1 = json.loads(open(res_fp, encoding="utf-8").read().strip())
            self.assertEqual(r1["status"], "work_missing")
            self.assertFalse(r1["graded"])
            self.assertEqual(r1["detail"].get("grader_error"), "work_missing")

            # 2) _verify_graded_results catches work_missing even if detail had no grader_error key
            want = [("std", "q1", 0)]
            last = {("std", "q1", 0): att}
            miss_r, err_r = bench_mod._verify_graded_results(runs_dir, want, last)
            self.assertEqual(miss_r, [])
            self.assertEqual(err_r, [("std", "q1", 0)])
            legacy_wm = dict(r1, detail={"error": "missing"})
            open(res_fp, "w", encoding="utf-8").write(json.dumps(legacy_wm) + "\n")
            miss_r2, err_r2 = bench_mod._verify_graded_results(runs_dir, want, last)
            self.assertEqual(err_r2, [("std", "q1", 0)])

            # 3) Restore _logs/rid_miss/work and re-run plain grade_runs (no --regrade) -> recovers & passes!
            wdir = os.path.join(runs_dir, "_logs", "rid_miss", "work")
            os.makedirs(wdir)
            open(os.path.join(wdir, "ANSWER.txt"), "w", encoding="utf-8").write("42\n")
            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "grade_runs.py"), "--runs", runs_dir, "--tasks", tasks_dir],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            rows = [json.loads(l) for l in open(res_fp, encoding="utf-8") if l.strip()]
            self.assertEqual(len(rows), 1)
            self.assertTrue(rows[0]["pass"])
            self.assertTrue(rows[0]["graded"])
            self.assertEqual(bench_mod._verify_graded_results(runs_dir, want, last), ([], []))

    def test_08_stage_summary_filters_usage_errors_to_planned_runs_only(self):
        import external_suite

        with tempfile.TemporaryDirectory() as td:
            tasks_dir = os.path.join(td, "tasks")
            tdir = os.path.join(tasks_dir, "T_CUR")
            os.makedirs(os.path.join(tdir, "workspace"))
            json.dump({"task_id": "T_CUR", "role": "main", "dimension": "知识", "source": "self",
                       "grader": "exact_int", "prompt": "T_CUR"},
                      open(os.path.join(tdir, "task.json"), "w", encoding="utf-8"))
            sha = external_suite.task_fingerprint(external_suite.load_task_dir(tdir), tdir)

            out_dir = os.path.join(td, "runs")
            os.makedirs(out_dir)
            open(os.path.join(out_dir, "attempts_std_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "T_CUR", "task_sha": sha, "rep": 0, "rid": "cur1", "tag": "cur1",
                            "status": "ok", "graded": True, "ts": 10.0}) + "\n"
            )
            # Current run returned 200, while an unrelated historical run returned 503
            with open(os.path.join(out_dir, "usage_std_r0.jsonl"), "w", encoding="utf-8") as f:
                f.write(json.dumps({"tag": "cur1", "status": 200, "dur_s": 1.0}) + "\n")
                f.write(json.dumps({"tag": "hist_unrelated", "status": 503, "dur_s": 0.5}) + "\n")

            self.assertTrue(bench_mod.stage_summary({}, [("std", [0])], out_dir, only={"T_CUR"}, split="all", tasks_dir=tasks_dir))

            # If current run itself had a 503 -> stage_summary MUST fail
            with open(os.path.join(out_dir, "usage_std_r0.jsonl"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"tag": "cur1", "status": 503, "dur_s": 0.5}) + "\n")
            self.assertFalse(bench_mod.stage_summary({}, [("std", [0])], out_dir, only={"T_CUR"}, split="all", tasks_dir=tasks_dir))

    def test_09_baseline_snapshot_reprices_under_current_price_table_and_discloses(self):
        import snapshot as snap_mod

        with tempfile.TemporaryDirectory() as td:
            cfg1 = os.path.join(td, "cfg1.json")
            cfg2 = os.path.join(td, "cfg2.json")
            json.dump({"currency": "CNY", "pricing_cny_per_mtok": {"cache_hit": 1.0, "cache_miss": 1.0, "output": 1.0}},
                      open(cfg1, "w", encoding="utf-8"))
            json.dump({"currency": "CNY", "pricing_cny_per_mtok": {"cache_hit": 2.0, "cache_miss": 2.0, "output": 2.0}},
                      open(cfg2, "w", encoding="utf-8"))

            runs1 = os.path.join(td, "runs1")
            runs2 = os.path.join(td, "runs2")
            os.makedirs(runs1); os.makedirs(runs2)
            open(os.path.join(runs1, "results_std_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "std", "task_id": "know-mmlupro-1", "task_sha": "sha1", "rep": 0, "rid": "s1",
                            "dimension": "知识", "status": "ok", "wall_s": 10.0, "graded": True, "pass": True,
                            "tag": "s1", "ts": 100.0, "host": "linux", "detail": {}}) + "\n"
            )
            open(os.path.join(runs1, "usage_std_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"tag": "s1", "status": 200, "dur_s": 2.0, "input_tokens": 1_000_000, "output_tokens": 1_000_000}) + "\n"
            )
            snap_path = os.path.join(td, "std_snap.json")
            snap = snap_mod.export_snapshot(runs1, "std", snap_path, cfg_path=cfg1)
            self.assertEqual(snap["currency"], "¥")
            self.assertAlmostEqual(snap["records"][0]["usage"]["cost"], 2.0, places=4)

            open(os.path.join(runs2, "results_ptc_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"arm": "ptc", "task_id": "know-mmlupro-1", "task_sha": "sha1", "rep": 0, "rid": "p1",
                            "dimension": "知识", "status": "ok", "wall_s": 10.0, "graded": True, "pass": True,
                            "tag": "p1", "ts": 100.0, "host": "linux", "detail": {}}) + "\n"
            )
            open(os.path.join(runs2, "usage_ptc_r0.jsonl"), "w", encoding="utf-8").write(
                json.dumps({"tag": "p1", "status": 200, "dur_s": 2.0, "input_tokens": 1_000_000, "output_tokens": 1_000_000}) + "\n"
            )

            out_json = os.path.join(td, "rep.json")
            out_md = os.path.join(td, "rep.md")
            env = dict(os.environ, PYTHONUTF8="1")
            p1 = subprocess.run([sys.executable, os.path.join(BENCH, "analyze.py"),
                                 "--runs", runs2, "--baseline", snap_path, "--base", "std",
                                 "--config", cfg2, "--out", out_md, "--json-out", out_json],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p1.returncode, 0, p1.stderr)
            rep = json.load(open(out_json, encoding="utf-8"))
            self.assertAlmostEqual(rep["paired"][0]["tok_ratio"], 1.0, places=4)
            self.assertAlmostEqual(rep["paired"][0]["cost_ratio"], 1.0, places=4)
            self.assertTrue(any("价表" in n for n in rep["meta"]["baseline_notes"]))
            self.assertAlmostEqual(rep["meta"]["baseline_recorded_cost"]["cost_recorded"], 2.0, places=4)
            ov = {o["arm"]: o for o in rep["overview"]}
            self.assertAlmostEqual(ov["std"]["cost"], 4.0, places=4)
            self.assertAlmostEqual(ov["std"]["cost_recorded"], 2.0, places=4)

            sc_out = os.path.join(td, "sc")
            p2 = subprocess.run([sys.executable, os.path.join(BENCH, "scorecard.py"),
                                 "--runs", runs2, "--baseline", snap_path, "--base", "std",
                                 "--config", cfg2, "--out", sc_out],
                                capture_output=True, text=True, encoding="utf-8", env=env)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            sc = json.load(open(sc_out + ".json", encoding="utf-8"))
            self.assertAlmostEqual(sc["cost"]["ptc"]["cost_ratio"], 1.0, places=4)
            self.assertTrue(any("价表" in n for n in sc["notes"]))

    def test_10_external_office_structural_grades_via_docker_entry(self):
        import external_suite
        import grade_runs
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            suite_dir = os.path.join(td, "office_suite")
            tdir = os.path.join(suite_dir, "O01")
            runs_dir = os.path.join(td, "runs")
            wdir = os.path.join(runs_dir, "_logs", "rid_o1", "work")
            os.makedirs(os.path.join(tdir, "inputs"))
            os.makedirs(os.path.join(wdir, "deliverables"))
            open(os.path.join(tdir, "inputs", "src.csv"), "w", encoding="utf-8").write("id,val\n1,10\n")
            open(os.path.join(tdir, "prompt.md"), "w", encoding="utf-8").write("Produce deliverables/out.csv")
            json.dump({"task_id": "O01", "outputs": {"out.csv": {"headers": ["id", "val"], "key": "id"}}},
                      open(os.path.join(tdir, "task_manifest.json"), "w", encoding="utf-8"))
            open(os.path.join(wdir, "deliverables", "out.csv"), "w", encoding="utf-8").write("id,val\n1,10\n")
            sha = external_suite.task_fingerprint(external_suite.load_task_dir(tdir), tdir)
            att = {"arm": "std", "task_id": "O01", "task_sha": sha, "rep": 0, "rid": "rid_o1", "graded": True, "status": "ok"}

            docker_calls = []

            def fake_docker_run(cmd, **kwargs):
                docker_calls.append(cmd)
                task_mount = next(a for a in cmd if a.endswith(":/task:ro"))[:-len(":/task:ro")]
                work_mount = next(a for a in cmd if a.endswith(":/work:rw"))[:-len(":/work:rw")]
                # Staged /task mount MUST have task_manifest.json + inputs/ (and no task.json FileNotFoundError!)
                self.assertTrue(os.path.isfile(os.path.join(task_mount, "task_manifest.json")))
                self.assertTrue(os.path.isdir(os.path.join(task_mount, "inputs")))
                g = grade.grade(task_mount, work_mount)
                return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(g, ensure_ascii=False) + "\n", stderr="")

            with mock.patch("subprocess.run", side_effect=fake_docker_run):
                r = grade_runs.grade_one(att, suite_dir, runs_dir, use_docker=True)

            self.assertEqual(len(docker_calls), 1)
            # 审计 G-09：结构兜底不判数值真值，结构通过记在 structural_pass，本条记为未评分、不进正确率
            self.assertTrue(r["structural_pass"])
            self.assertIs(r["graded"], False)
            self.assertFalse(r["pass"])
            self.assertTrue(r["graded_on"].endswith("+docker"))
            self.assertEqual(r["detail"].get("mode"), "structural_only")


if __name__ == "__main__":
    unittest.main()
