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
        for name in ("v1-core", "quick", "plugin-stress", "permissive", "full"):
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["missing"], [])
        self.assertEqual(rows["v1-core"]["n_tasks"], 104)
        self.assertEqual(rows["v1-core"]["n_clusters"], 87)
        self.assertEqual(rows["plugin-stress"]["n_tasks"], 10)
        self.assertEqual(rows["plugin-stress"]["n_clusters"], 10)
        self.assertEqual(rows["quick"]["n_tasks"], 24)
        self.assertEqual(rows["quick"]["n_clusters"], 24)
        self.assertEqual(rows["full"]["n_tasks"], 114)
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
            self.assertAlmostEqual(dg["api_h"], 25.0 / 3600.0, places=6)
            self.assertAlmostEqual(dg["local_h"], 15.0 / 3600.0, places=6)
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


if __name__ == "__main__":
    unittest.main()
