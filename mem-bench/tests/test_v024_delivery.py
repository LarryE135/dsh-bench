"""Release regressions: no external services or private benchmark material required."""
import contextlib
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

import cli
from adapters.base import RetrievedChunk
from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter, StandardRAGAdapter
from adapters.plugins.dsh_plugin_template import HTTPDSHPluginAdapter
from harness.advanced_audits import run_budget_frontier_audit
from harness.context_tap import diagnostic_context
from harness.dataset_io import DatasetIntegrityError, validate_replay_suite, verify_sha256_manifest
from harness.dataset_audit import audit_dataset
from harness.integrity import ManifestIntegrityError
from harness.lifecycle import run_lifecycle_audit
from harness.plugin_isolation import PluginRPCError, SubprocessPluginAdapter
from harness.preflight import check_adapter_contract, run_preflight
from harness.span_scaling import run_span_scaling_benchmark
from harness.stress_audits import run_order_bias_audit
from harness.verification import receipt, verify_report
from scoring.bootstrap import stratified_cluster_bootstrap, paired_bootstrap_compare

ROOT = Path(__file__).resolve().parents[1]
PRICE = ROOT / 'spec/price_table_v1.json'


class Overflow(NoMemoryWindowAdapter):
    def retrieve(self, *args):
        return [RetrievedChunk('1', '噪音' * 200 + ' 星海一号 9443 林工 每周日凌晨两点 每30天 上海张江B区 8443 15分钟内')]


class Bad(NoMemoryWindowAdapter):
    def retrieve(self, *args):
        return ['not a chunk']


class DiagnosticCases(unittest.TestCase):
    def test_truncation_and_id_only(self):
        chunks = [RetrievedChunk('a', 'not visible', id_only=True), RetrievedChunk('b', '前缀 abc 后缀')]
        self.assertEqual(diagnostic_context(chunks, 3), ('\n前缀 abc', 5))

    def test_span_does_not_credit_overflow(self):
        row, = run_span_scaling_benchmark(Overflow(), tiers=[10], budget_tokens=16)
        self.assertEqual((row.full_evidence_rate, row.budget_violations), (0, 4))

    def test_frontier_does_not_credit_overflow(self):
        data = run_budget_frontier_audit(Overflow(), [16, 32])
        self.assertEqual(data.aubrc, 0)
        self.assertEqual(data.over_budget_by_budget, {16: 4, 32: 4})

    def test_invalid_budgets(self):
        for budgets in ([], [0], [True], [1, 1]):
            with self.assertRaises(ValueError):
                run_budget_frontier_audit(NoMemoryWindowAdapter(), budgets)
        for tiers in ([], [-1], [2, 1], [20, 20]):
            with self.assertRaises(ValueError):
                run_span_scaling_benchmark(NoMemoryWindowAdapter(), tiers)

    def test_positive_and_negative_controls(self):
        first = run_lifecycle_audit(FullStateMemoryAdapter(), cases=4)
        self.assertEqual(first, run_lifecycle_audit(FullStateMemoryAdapter(), cases=4))
        self.assertTrue(first['passed'])
        rag = run_lifecycle_audit(StandardRAGAdapter(), cases=4)
        self.assertEqual(rag['by_stage']['forget']['fail'], 4)
        self.assertFalse(rag['passed'])

    def test_no_free_forgetting(self):
        data = run_lifecycle_audit(NoMemoryWindowAdapter(), cases=3)
        for stage in ('forget_immediate', 'forget', 'reset'):
            self.assertEqual(data['by_stage'][stage]['inconclusive'], 3)
        self.assertFalse(data['passed'])

    def test_position_clock_follows_ingestion(self):
        class Recording(NoMemoryWindowAdapter):
            def reset(self, namespace):
                self.times = []
            def ingest_turn(self, event):
                self.times.append(event.logical_time)
        ad = Recording()
        run_order_bias_audit(ad)
        self.assertEqual(ad.times, sorted(set(ad.times)))

    def test_http_does_not_coerce_malformed_results(self):
        ad = HTTPDSHPluginAdapter('p', 'p', '1', 'c', 'http://localhost', None)
        for body in ({}, {'chunks': [None]}, {'chunks': [{'text': 'ok', 'id': 42}]}, {'chunks': [{'text': None}]}, {'chunks': [{'text': 'ok', 'id_only': 'false'}]}):
            with patch.object(ad, '_post', return_value=body), self.assertRaises(ValueError):
                ad.retrieve('u', '?', 8)

    def test_bad_second_plugin_fails_preflight(self):
        self.assertTrue(check_adapter_contract(Bad()))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['preflight', '--adapter', 'adapters.baselines:FullStateMemoryAdapter',
                                       '--adapter', 'tests.test_v024_delivery:Bad']), 1)

    def test_non_linux_does_not_claim_jail(self):
        with patch('harness.plugin_isolation.sys.platform', 'win32'):
            with self.assertRaises(PluginRPCError):
                SubprocessPluginAdapter('adapters.baselines:FullStateMemoryAdapter', jail='require')
            with self.assertRaises(PluginRPCError):
                SubprocessPluginAdapter('adapters.baselines:FullStateMemoryAdapter', prelaunch_checks=([], []))

    def test_example_through_plugin_path(self):
        ad = SubprocessPluginAdapter('recent_memory:RecentMemory', plugin_paths=[str(ROOT / 'examples')], jail='off')
        self.addCleanup(ad.close)
        self.assertEqual(check_adapter_contract(ad), [])
        self.assertFalse(ad.metadata().supports_state_snapshot)
        data = run_lifecycle_audit(ad, cases=1)
        self.assertEqual(data['by_stage']['write']['pass'], 1)
        self.assertEqual(data['by_stage']['forget_immediate']['fail'], 1)
        self.assertFalse(data['passed'])
        self.assertEqual(data['over_budget'], 0)
        wider = run_lifecycle_audit(ad, cases=1, budget=512)
        self.assertEqual(wider['by_stage']['forget']['fail'], 1)

    def test_subprocess_chinese(self):
        ad = SubprocessPluginAdapter('adapters.baselines:FullStateMemoryAdapter', jail='off')
        self.addCleanup(ad.close)
        self.assertTrue(run_lifecycle_audit(ad, cases=1)['passed'])
        ad.close()


class FrozenPlan(unittest.TestCase):
    def setUp(self):
        self.suite = json.loads((ROOT / 'datasets/dev/main_suite.json').read_bytes())

    def test_duplicate_checkpoint(self):
        cp = self.suite['state_chains'][0]['checkpoints']
        cp.append(cp[0])
        with self.assertRaisesRegex(DatasetIntegrityError, 'duplicate checkpoint_id'):
            validate_replay_suite(self.suite)

    def test_invalid_cutoff_type_or_subject(self):
        for val in (True, 0, 7000, 1.0, '1'):
            self.suite['questions'][0]['cutoff_turn'] = val
            with self.assertRaises(DatasetIntegrityError):
                validate_replay_suite(self.suite)
            self.assertFalse(audit_dataset(self.suite).passed)

    def test_group_cannot_cross_strata(self):
        self.suite['questions'][0]['stratum_id'] = 'other'
        with self.assertRaisesRegex(DatasetIntegrityError, 'multiple strata'):
            validate_replay_suite(self.suite)

    def test_foreign_evidence_not_counted(self):
        self.suite['questions'][0]['subject_id'] = 'absent'
        self.assertFalse(audit_dataset(self.suite).passed)

    def test_time_inversion(self):
        self.suite['turns'][1]['logical_time'] = '2000-01-01T00:00:00Z'
        with self.assertRaisesRegex(DatasetIntegrityError, 'logical_time'):
            validate_replay_suite(self.suite)

    def test_regenerated_checksums_not_equivalent_to_release(self):
        from harness.dataset_io import generate_sha256_manifest, verify_public_datasets
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copytree(ROOT / 'datasets', root / 'datasets')
            fixture = root / 'datasets/dev/main_suite.json'
            fixture.write_bytes(fixture.read_bytes() + b' ')
            generate_sha256_manifest(root / 'datasets')
            with self.assertRaisesRegex(DatasetIntegrityError, 'frozen release'):
                verify_public_datasets(root / 'datasets')

    def test_invalid_checkpoint_state(self):
        self.suite['state_chains'][0]['checkpoints'][0]['expected_canonical_state'] = 'unknown'
        with self.assertRaisesRegex(DatasetIntegrityError, 'invalid checkpoint state'):
            validate_replay_suite(self.suite)

    def test_empty_manifest_is_not_a_valid_dataset(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'SHA256SUMS.json'
            path.write_text('{"format":"mem-bench-sha256/1","files":{}}')
            with self.assertRaises(DatasetIntegrityError):
                verify_sha256_manifest(path.parent)

    def test_changed_valid_json_and_missing_suite_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            shutil.copytree(ROOT / 'spec', root / 'spec')
            (root / 'spec/price_table_v1.json').write_text('{}')
            result = run_preflight(root)
            self.assertFalse(result.passed or result.dataset_audit_passed or result.spec_ok)


class Statistics(unittest.TestCase):
    def test_vector_is_one_pass_and_matches_scalar_and_pair(self):
        strata = {'甲': ['z', 'a', 'b'], 'a': ['x', 'y']}
        calls = []
        def metric(p):
            return sum(g == 'z' for g, _ in p['甲'])
        def vector(p):
            calls.append(1)
            return {'x': metric(p), 'y': -metric(p)}
        result = stratified_cluster_bootstrap(strata, vector, 100, metric_names=['x', 'y'])
        self.assertEqual(len(calls), 101)
        self.assertEqual(result['x'], stratified_cluster_bootstrap(strata, metric, 100))
        paired = paired_bootstrap_compare('X', 'Y', 'm', strata, metric, metric, 1, 1, 100)
        self.assertEqual(paired.index_sha256, result['x'].index_sha256)
        self.assertEqual((paired.delta_ci_low, paired.delta_ci_high), (0, 0))

    def test_bad_plans(self):
        for strata in ({}, {'s': []}, {'s': ['x', 'x']}, {'s|k': ['x']}):
            with self.assertRaises(ValueError):
                stratified_cluster_bootstrap(strata, lambda _: 0, 2)
        with self.assertRaises(ValueError):
            paired_bootstrap_compare('X', 'Y', 'm', {'s': ['a']}, sum, sum, 1, 1, 0)

    def test_nonfinite_estimates(self):
        for value in (float('inf'), float('nan'), True):
            with self.assertRaises(ValueError):
                stratified_cluster_bootstrap({'s': ['a']}, lambda _: value, 10)
            with self.assertRaises(ValueError):
                paired_bootstrap_compare('X', 'Y', 'm', {'s': ['a']}, lambda _: value, lambda _: 1, 1, 1, 10)

    def test_absent_point_cannot_get_ci(self):
        def missing(p):
            return None if p['s'][0][1].endswith('orig') else 1
        result = stratified_cluster_bootstrap({'s': ['a']}, missing, 10)
        self.assertEqual((result.status, result.ci_low, result.valid_resamples), ('不可判', None, 10))


class Delivery(unittest.TestCase):
    def test_diagnostic_exit_and_output_directory(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            for index, (command, output) in enumerate([('full-audit', 'diagnostic_scorecard.json'), ('lifecycle-audit', 'lifecycle_audit.json')]):
                strict_dir = Path(td) / f'{index}-strict'
                args = [command, '--runs-dir', str(strict_dir), '--adapter', 'adapters.baselines:NoMemoryWindowAdapter']
                self.assertEqual(cli.main(args + ['--strict']), 1)
                self.assertTrue((strict_dir / output).is_file())
                # Explicit diagnostic output dirs are new/empty by contract; a
                # second run into the same directory must not overwrite results.
                self.assertEqual(cli.main(args), 2)
                self.assertEqual(cli.main([command, '--runs-dir', str(Path(td) / f'{index}-plain'),
                                           '--adapter', 'adapters.baselines:NoMemoryWindowAdapter']), 0)

    def test_broken_adapter_does_not_discard_other_lifecycle_results(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            args = ['lifecycle-audit', '--cases', '1', '--runs-dir', td,
                    '--adapter', 'tests.test_v024_delivery:Bad', '--adapter', 'adapters.baselines:FullStateMemoryAdapter']
            self.assertEqual(cli.main(args), 1)
            bad, good = json.loads((Path(td) / 'lifecycle_audit.json').read_bytes())['results']
            self.assertEqual(bad['execution_error'], 'ValueError')
            self.assertTrue(good['passed'])

    def test_reconcile_all_runs_and_reject_edits(self):
        with tempfile.TemporaryDirectory() as td, contextlib.redirect_stdout(io.StringIO()):
            args = ['eval', '--runs-dir', td, '--adapter', 'adapters.baselines:FullStateMemoryAdapter',
                    '--runs', '2', '--bootstrap', '10', '--no-real-install-smoke']
            self.assertEqual(cli.main(args), 0)
            board = Path(td) / 'smoke_leaderboard.json'
            report = json.loads(board.read_bytes())
            self.assertEqual(verify_report(board, PRICE)['scheduled_questions'], 200)
            # Even a freshly generated receipt cannot reconcile mistaken attribution
            # counts with the independently recorded per-question verdicts.
            proof = board.with_suffix('.receipt.json')
            original = board.read_bytes(), proof.read_bytes()
            for change_run in (False, True):
                changed = json.loads(original[0])
                item = changed['results'][0]
                tables = [item['error_attribution']]
                if change_run:
                    tables.append(item['diagnostics']['attribution_by_run']['run_1'])
                for table in tables:
                    self.assertGreater(table['strict_pass'], 0)
                    table['strict_pass'] -= 1
                    stage = 'generation_or_boundary_failure'
                    table[stage] = table.get(stage, 0) + 1
                board.write_text(json.dumps(changed), encoding='utf-8')
                proof.write_text(json.dumps(receipt(board.parent, board.stem, changed['results'])), encoding='utf-8')
                with self.assertRaisesRegex(ManifestIntegrityError, 'attribution mismatch'):
                    verify_report(board, PRICE)
            board.write_bytes(original[0])
            proof.write_bytes(original[1])
            for r in report['results']:
                self.assertEqual(sum(r['error_attribution'].values()), 100)
                self.assertEqual(r['error_attribution']['strict_pass'], r['raw_metrics']['strict_passes'])
                for key in ('by_type', 'by_suite'):
                    self.assertEqual(sum(v['scheduled'] for v in r['diagnostics'][key].values()), 100)
            for file in (board, board.with_suffix('.html'), board.with_suffix('.md'),
                         next(Path(td).glob('*/run_1/*__03_answers.jsonl')),
                         next(Path(td).glob('*/run_1/05_metering_ledger.jsonl'))):
                before = file.read_bytes()
                file.write_bytes(before[:-20])
                with self.assertRaises(ManifestIntegrityError):
                    verify_report(board, PRICE)
                file.write_bytes(before)
            self.assertEqual(cli.main(args + ['--rejudge-only']), 0)
            self.assertEqual(verify_report(board, PRICE)['scheduled_questions'], 200)
