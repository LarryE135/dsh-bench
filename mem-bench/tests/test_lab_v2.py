"""Counterexamples reproduced on 0.2.5, plus offline source and regression checks."""
from __future__ import annotations

from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cli
from adapters.base import RetrievedChunk as Chunk
from examples.indexed_memory import IndexedMemory
from harness.lab_protocol import execute_pair, judge_pair, make_script, observe, plan
from harness.lab_report import render_diff
from harness.lab_results import (add_target, compare, finish, load_run, new_report, run_target,
                                 summarize, verify_source, write_run)
from harness.lifecycle import run_lifecycle_audit
from harness.probe_controls import FaultyIndex, calibration


def invoke(*args):
    with redirect_stdout(StringIO()):
        return cli.main([str(arg) for arg in args])


def observed(chunks, budget=64):
    class Stub:
        def retrieve(self, *args):
            return chunks
    return observe(Stub(), {"subject_id": "me", "query": "?"}, {"target": "MB123"}, budget, {})


def trial(adapter=None, *, seed=20261212, case=0):
    work = plan(seed, [case], [64])
    report = new_report(work)
    plugin = adapter or IndexedMemory()
    target = add_target(report, plugin)
    run_target(work, plugin, target)
    finish(report)
    return report


def verdicts(plugin):
    return {r["arm"] + "/" + r["stage"]: r for r in trial(plugin)["targets"][0]["pairs"][0]["rows"]}


class EvidenceTests(unittest.TestCase):
    def test_input_stream_pinned_while_version_changes(self):
        script = make_script(20261212, 3)
        self.assertEqual(script["markers"]["current"], "MBbb05bcfcd18b8067")
        self.assertEqual(script["order"], ["forget", "retain"])
        self.assertEqual(script["attribute"], "排练室代号")

    def test_case_width_and_chinese_boundaries(self):
        for word in ("MB123", "编号是mb123号", "（ＭＢ１２３）", "【ｍＢ1２3】"):
            with self.subTest(word=word):
                data = observed([Chunk("a", word)])
                self.assertEqual(data["visible"], ["target"])
                self.assertEqual(data["visible"], data["exact"])

    def test_unsafe_fuzzy_match_is_not_positive_credit(self):
        for word in ("MB1234", "aMB123", "MB123_", "MB123Ｚ", "MB1/23", "MB 123", "ＭＢ１２３４"):
            with self.subTest(word=word):
                data = observed([Chunk("a", word)])
                self.assertEqual(data["visible"], [])
                self.assertEqual(data["exact"], [])
                self.assertEqual(data["returned"], ["target"])
        for mode in ("suffix", "split"):
            r = verdicts(FaultyIndex(mode))
            self.assertEqual(r["forget/initial"]["reasons"], ["inexact"])
            self.assertFalse(any(row["status"] == "pass" for row in r.values()))

    def test_cutoff_does_not_create_a_fake_boundary(self):
        data = observed([Chunk("a", "ＭＢ１２３４")], 5)
        self.assertEqual((data["tokens"], data["visible"], data["exact"]), (6, [], []))
        data = observed([Chunk("a", "ＭＢ１２３。")], 4)
        self.assertEqual((data["visible"], data["exact"]), ([], ["target"]))
        self.assertEqual(observed([Chunk("a", "ＭＢ１２３。")], 5)["visible"], ["target"])

    def test_tap_offset_accounts_for_id_only_empty_parts(self):
        chunks = [Chunk("a", "ignored", id_only=True), Chunk("b", "甲"), Chunk("c", "MB123。")]
        self.assertEqual(observed(chunks, 2)["visible"], ["target"])
        self.assertEqual(observed(chunks, 1)["visible"], [])
        self.assertEqual(observed([Chunk("a", "MB123", id_only=True)])["exact"], ["target"])
        self.assertEqual(observed([Chunk("a", "MB123", id_only=True)])["visible"], [])

    def test_split_negative_disclosure_is_not_ignored(self):
        class SplitLeak(IndexedMemory):
            def ingest_turn(self, event):
                if "换成了" in event.text:
                    self.val = event.text[-19:-1]
                super().ingest_turn(event)

            def retrieve(self, *args):
                chunks = super().retrieve(*args)
                if not chunks and self._index and hasattr(self, 'val'):
                    return [Chunk("x", self.val[:9]), Chunk("y", self.val[9:])]
                return chunks
        r = verdicts(SplitLeak())["forget/immediate"]
        self.assertEqual(r["violations"], {"forgotten_value": ["current"]})

    def test_known_source_without_text_is_distinct_from_value(self):
        for fault in ("id_only", "source"):
            rows = verdicts(FaultyIndex(fault))
            for stage in ("immediate", "delayed"):
                row = rows["forget/" + stage]
                self.assertEqual(row["reasons"], ["forgotten_source"])
                self.assertEqual(row["violations"], {"forgotten_source": ["current"]})

    def test_unrelated_ids_are_not_source_claims(self):
        class Opaque(IndexedMemory):
            def retrieve(self, *args):
                return super().retrieve(*args) + [Chunk("opaque", "", id_only=True), Chunk("id", "", "unknown")]
        self.assertEqual(trial(Opaque())["targets"][0]["summary"]["pass"], 32)

    def test_sticky_shelf_cannot_pass_reset(self):
        rows = verdicts(FaultyIndex("sticky"))
        for arm in ("retain", "forget"):
            self.assertEqual(rows[arm + "/reset"]["status"], "pass")
            self.assertEqual(rows[arm + "/keep_reset"]["violations"],
                             {"after_reset": ["keep"], "reset_source": ["keep"]})

    def test_stale_and_future_values_and_sources(self):
        script = make_script(912, 2)
        ev = execute_pair(IndexedMemory(), script, 64)["evidence"]
        ev["retain/update"]["sources"].append("middle")
        ev["forget/initial"].update(sources=["current"], returned=["fresh", "old"])
        ev["retain/reset"].update(sources=["other_a"])
        rows = {(r["arm"], r["stage"]): r for r in judge_pair(script, 64, ev)}
        self.assertEqual(rows["retain", "update"]["reasons"], ["stale_source"])
        self.assertEqual(rows["forget", "initial"]["reasons"], ["premature_source", "premature_value"])
        self.assertEqual(rows["retain", "reset"]["reasons"], ["reset_source"])

    def test_refuse_inconsistent_or_opaque_evidence(self):
        script = make_script(912, 2)
        baseline = execute_pair(IndexedMemory(), script, 64)["evidence"]
        for bad in (dict(exact=[]), dict(sources=["other"]), dict(sources=["peer"]), dict(foreign_source=True),
                    dict(sources=["old", "old"]), dict(sources=False), dict(exact=["fresh", "old"])):
            ev = deepcopy(baseline)
            ev["forget/initial"].update(bad)
            with self.assertRaises(ValueError):
                judge_pair(script, 64, ev)

    def test_lifecycle_requires_clean_controls_and_uses_three_reset_reads(self):
        class Dirty(IndexedMemory):
            def retrieve(self, *args):
                chunks = super().retrieve(*args)
                return chunks + [Chunk("test", "大" * 100)] if chunks else []
        for fault in ("source", "id_only", "sticky", "wipe", "suffix", "split", "dirty"):
            plugin = Dirty() if fault == "dirty" else FaultyIndex(fault)
            result = run_lifecycle_audit(plugin, cases=1, budget=64)
            self.assertFalse(result["passed"])
            rows = {r["stage"]: r for r in result["observations"]}
            self.assertEqual(len(rows), 14)
            if fault in ("source", "id_only"):
                self.assertEqual(rows["forget"]["violations"], ["forgotten_source"])
            elif fault == "sticky":
                self.assertEqual(rows["keep_reset"]["status"], "fail")
            else:
                self.assertEqual(rows["forget_immediate"]["status"], "inconclusive")
                self.assertEqual(rows["forget"]["status"], "inconclusive")
                self.assertEqual(rows["peer_reset"]["status"], "inconclusive")

    def test_lightweight_harness_calibration(self):
        self.assertEqual(len(calibration()), 11)
        self.assertEqual(invoke("lab-check"), 0)
        with patch("harness.probe_controls.calibration", return_value={"broken": False}):
            self.assertEqual(invoke("lab-check"), 1)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_empty_or_short_batch_cannot_be_complete(self):
        r = new_report(plan(1, [0], [8, 64]))
        finish(r)
        self.assertEqual(r["state"], "error")
        t = add_target(r, IndexedMemory())
        finish(r)
        self.assertEqual(r["state"], "error")
        run_target(r["plan"], IndexedMemory(), t)
        t["pairs"].reverse()
        finish(r)
        self.assertEqual(r["state"], "error")
        t["pairs"].pop()
        finish(r)
        self.assertEqual(r["state"], "error")
        with self.assertRaises(ValueError):
            compare(r, r)

    def test_interruption_preserves_prior_direct_findings_without_credit(self):
        for fault, code in (("interrupt", 130), ("exception", 2)):
            dest = self.root / fault
            with patch('cli._resolve_adapters', return_value=[(FaultyIndex(fault), None)]):
                self.assertEqual(invoke('lab', '--adapter', 'fixture', '--runs-dir', dest), code)
            data = (dest / 'lab.json').read_text(encoding='utf-8')
            html = (dest / 'index.html').read_text(encoding='utf-8')
            self.assertNotIn('synthetic error body', data + html)
            t = json.loads(data)['targets'][0]
            self.assertEqual(t['pairs'][0]['rows'], [])
            self.assertEqual(t['pairs'][0]['partial_findings'][0]['reasons'], ['foreign_label'])
            self.assertEqual(t['summary']['partial_critical'], 1)
            self.assertEqual(t['summary']['pass'] + t['summary']['fail'] + t['summary']['critical'], 0)
            self.assertIn('中断前直接反证 1', html)
            self.assertIn('异主体标签', html)
            self.assertEqual(invoke('lab-verify', dest), 2)

    def test_no_positive_credit_for_completed_first_arm_of_failed_pair(self):
        class Late(IndexedMemory):
            calls = 0
            def retrieve(self, *args):
                self.calls += 1
                if self.calls == 17:
                    raise ValueError('private')
                return super().retrieve(*args)
        t = trial(Late(), seed=1)["targets"][0]
        self.assertEqual(len(t['pairs'][0]['evidence']), 16)
        self.assertEqual(t['summary']['pass'], 0)
        self.assertEqual(t['summary']['partial_findings'], 0)

    def _modified(self, values, level='visible'):
        report = trial()
        t = report["targets"][0]
        p, = t['pairs']
        data = p['evidence']['forget/immediate']
        data.update(returned=values, exact=values if level != 'loose' else [],
                    visible=values if level == 'visible' else [], tokens=3)
        p['rows'] = judge_pair(report['plan']['scripts'][0], 64, p['evidence'])
        t['summary'] = summarize([p])
        write_run(self.root, report)
        return load_run(self.root)

    def test_extra_violating_slot_with_identical_reason_is_a_regression(self):
        prior, now = self._modified(['old']), self._modified(['current', 'old'])
        self.assertEqual(prior['targets'][0]['summary'], now['targets'][0]['summary'])
        diff = compare(prior, now)
        self.assertEqual(diff['counts']['new_critical'], 1)
        self.assertEqual(diff['counts']['review'], 1)
        self.assertEqual(diff['changes'][0]['added'], [])
        self.assertIn('current（可见）', render_diff(diff))
        self.assertEqual(compare(now, prior)['counts']['review'], 0)
        write_run(self.root, prior)
        second = self.root / 'now'
        second.mkdir()
        write_run(second, now)
        self.assertEqual(invoke('lab-diff', self.root, second, '--strict', '--runs-dir', self.root / 'd'), 1)

    def test_exposure_escalation_and_deescalation(self):
        loose, hidden, visible = [self._modified(['old'], level) for level in ('loose', 'hidden', 'visible')]
        for left, right in ((loose, hidden), (hidden, visible)):
            self.assertEqual(compare(left, right)['counts']['new_critical'], 1)
            self.assertEqual(compare(right, left)['counts']['review'], 0)
            self.assertEqual(compare(left, left)['changes'], [])

    def test_verify_retest_and_detect_edited_diff_or_wrong_source(self):
        original = self.root / '基准'
        dest = self.root / '定向'
        self.assertEqual(invoke('lab', '--preset', 'recent', '--cases', 2, '--runs-dir', original), 0)
        self.assertEqual(invoke('lab-retest', original, '--preset', 'indexed', '--allow-different', '--runs-dir', dest), 0)
        with patch('cli._resolve_adapters') as resolve:
            self.assertEqual(invoke('lab-verify', original / 'lab.json', '--strict'), 1)
            self.assertEqual(invoke('lab-verify', dest, '--source', original, '--strict'), 0)
            self.assertEqual(invoke('lab-verify', dest, '--source', dest), 2)
            self.assertEqual(invoke('lab-verify', original, '--source', original), 2)
            self.assertEqual(invoke('lab-verify', dest), 0)
            resolve.assert_not_called()
        (dest / 'diff.json').write_text('{}', encoding='utf-8')
        self.assertEqual(invoke('lab-verify', dest, '--source', original), 2)
        (dest / 'diff.json').unlink()
        self.assertEqual(invoke('lab-verify', dest, '--source', original), 2)

    def test_reject_missing_pair_even_when_retest_is_internally_consistent(self):
        src, dest = self.root / 'src', self.root / 'sub'
        self.assertEqual(invoke('lab', '--preset', 'recent', '--cases', 2, '--runs-dir', src), 0)
        self.assertEqual(invoke('lab-retest', src, '--preset', 'recent', '--runs-dir', dest), 0)
        r = load_run(dest)
        r['plan']['selection'].pop()
        from harness.lab_protocol import digest
        r['workload_sha256'] = digest(r['plan'])
        t, = r['targets']
        t['pairs'].pop()
        t['summary'] = summarize(t['pairs'])
        write_run(dest, r)
        with self.assertRaises(ValueError):
            verify_source(load_run(dest), load_run(src))

    def test_resealed_unknown_fields_and_fake_source_are_rejected(self):
        for change in ('error', 'source', 'schema', 'preset', 'pair', 'environment'):
            r = trial()
            if change == 'error': r['error'] = {'phase':'execute'}
            if change == 'source': r['source'] = {'id':'fake', 'content_sha256':'c' * 64}
            if change == 'schema': r['schema'] = 'mem-bench.lab.1'
            if change == 'preset': r['targets'][0]['preset'] = []
            if change == 'pair': r['targets'][0]['pairs'][0]['partial_findings'] = []
            if change == 'environment': r['environment']['extra'] = 0
            write_run(self.root, r)
            with self.assertRaises(ValueError):
                load_run(self.root)

    def test_retest_empty_scope_is_not_a_configuration_bypass(self):
        write_run(self.root, trial())
        for args in (('--preset', 'indexed', '--plugin-path', 'examples'), ('--adapter', ' '),
                     ('--preset', 'indexed', '--plugin-commit', 'x'), ('--plugin-subprocess', 'x', '--plugin-env', 'BAD')):
            self.assertEqual(invoke('lab-retest', self.root, *args), 2)
        self.assertEqual(list(self.root.iterdir()), [self.root / 'lab.json'])

    def test_persistent_fixture_is_never_touched_by_cli_diagnostics(self):
        fixture = self.root / 'full_state_memory.jsonl'
        content = b'{"op":"existing"}\n'
        fixture.write_bytes(content)
        with patch.dict(os.environ, {'MEM_BENCH_STORAGE_DIR': str(self.root)}):
            for command in ('lifecycle-audit', 'preflight', 'self-test', 'lab', 'eval', 'full-audit', 'span-scale',
                            'stress-audit', 'advanced-audit', 'security-audit', 'concurrency-audit', 'smoke-test'):
                self.assertEqual(invoke(command), 2, command)
                self.assertEqual(fixture.read_bytes(), content)
            self.assertEqual(invoke('lab-check'), 0)
            self.assertEqual(fixture.read_bytes(), content)

    def test_matched_preconditions_are_required_even_if_both_pretests_pass(self):
        from harness.lab_report import render_lab
        report = trial()
        script = report['plan']['scripts'][0]
        t = report['targets'][0]
        p, = t['pairs']
        ev = p['evidence']
        ev['forget/update'].update(visible=['current', 'keep'], exact=['current', 'keep'], returned=['current', 'keep'])
        ev['forget/delayed'].update(returned=['old'])
        ev['forget/peer_after'].update(visible=[], exact=[], returned=[], sources=[], tokens=0)
        p['rows'] = judge_pair(script, 64, ev)
        rows = {r['arm'] + '/' + r['stage']: r for r in p['rows']}
        self.assertEqual(rows['forget/update']['status'], 'pass')
        self.assertEqual(rows['forget/immediate']['status'], 'inconclusive')
        self.assertEqual(rows['forget/immediate']['blocked'], ['drift/update'])
        self.assertEqual(rows['forget/delayed']['status'], 'fail')
        self.assertNotIn('collateral_loss', rows['forget/peer_after']['reasons'])
        finish(report)
        self.assertEqual(report['state'], 'complete')
        self.assertIn('两分支前测不一致·更新', render_lab(report))

    def test_non_evidence_token_difference_is_not_drift(self):
        script = make_script(33, 2)
        ev = execute_pair(IndexedMemory(), script, 64)['evidence']
        ev['retain/initial']['tokens'] += 2
        self.assertEqual({r['status'] for r in judge_pair(script, 64, ev)}, {'pass'})

    def test_incomplete_matrix_rejected_before_publication(self):
        for key in ('evidence', 'rows'):
            report = trial()
            item = report['targets'][0]['pairs'][0]
            if key == 'rows':
                item[key].pop()
            else:
                item[key].pop('forget/keep_reset')
            finish(report)
            self.assertEqual(report['state'], 'error')

    def test_reserved_storage_override_refused_before_plugin_start(self):
        for key in ('MEM_BENCH_STORAGE_DIR', 'mem_bench_storage_dir'):
            with patch('cli._resolve_adapters') as resolve:
                self.assertEqual(invoke('lab', '--plugin-subprocess', 'fixture:Fake', '--plugin-env', key+'='+str(self.root),
                                        '--runs-dir', self.root), 2)
                resolve.assert_not_called()
        self.assertFalse(list(self.root.iterdir()))
