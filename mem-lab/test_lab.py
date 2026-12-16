"""Offline checks for the public lab utilities. No installed plugin required."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import audit_run
import blind_sampling
import bridge_pmem
from public_replay import RETRIEVAL_SUFFIX, load_suites, read_jsonl


class LabTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def audit(self):
        output = io.StringIO()
        with patch.object(sys, 'argv', ['audit_run.py', str(self.root)]), contextlib.redirect_stdout(output):
            code = audit_run.main()
        return code, json.loads(output.getvalue())

    def test_empty_or_incomplete_run_does_not_pass(self):
        self.assertEqual(self.audit()[0], 1)
        (self.root / 'candidate-toy' / 'run_1').mkdir(parents=True)
        code, report = self.audit()
        self.assertEqual(code, 1)
        self.assertEqual(report['risk_status'], 'invalid')

    def replay(self):
        folder = self.root / 'candidate-toy' / 'run_1'
        folder.mkdir(parents=True)
        paths = []
        for suite in load_suites().values():
            rows = [{'qid': q['qid'], 'chunks': [{'subject_id': q['subject_id']}]}
                    for q in reversed(suite['questions'])]
            if len(rows) == 1:
                rows[0]['chunks'][0]['subject_id'] = 'someone_else'
            path = folder / (suite['suite_id'] + RETRIEVAL_SUFFIX)
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
            paths.append(path)
        return paths

    def test_boundary_finding_is_distinct_from_incomplete_data(self):
        self.replay()
        code, report = self.audit()
        self.assertEqual(code, 0)
        self.assertEqual(report['risk_status'], 'boundary_risk')
        self.assertEqual(report['boundary_finding_count'], 1)
        self.assertEqual(report['stats']['runs_complete_50q'], 1)
        (self.root / 'candidate-toy' / 'run_2').mkdir()
        self.assertEqual(self.audit()[0], 1)

    def test_audit_and_sampling_reject_wrong_coverage_before_model_call(self):
        main, peer, *_ = self.replay()
        rows = read_jsonl(main)
        other = read_jsonl(peer)[0]
        with patch.object(blind_sampling, 'RUNS', self.root):
            self.assertEqual(len(blind_sampling.run_rows('.', load_suites())), 50)
            for replacement in (rows[0], other, {}, dict(rows[-1], chunks=None)):
                with self.subTest(replacement=replacement):
                    changed = [*rows[:-1], replacement]
                    main.write_text(''.join(json.dumps(row) + '\n' for row in changed), encoding='utf-8')
                    code, report = self.audit()
                    self.assertEqual(code, 1)
                    self.assertEqual(report['stats']['runs_complete_50q'], 0)
                    with self.assertRaises(ValueError):
                        blind_sampling.run_rows('.', load_suites())

    def test_audit_rejects_extra_suite_and_invalid_json(self):
        main, *_ = self.replay()
        main.write_text('bad json\n', encoding='utf-8')
        self.assertIn('invalid JSON', self.audit()[1]['integrity_errors'][0])
        main.with_name('extra' + RETRIEVAL_SUFFIX).write_text('', encoding='utf-8')
        self.assertIn('unexpected', self.audit()[1]['integrity_errors'][0])

    def test_pmem_append_only_and_separate_stores(self):
        state = bridge_pmem.BridgeState(self.root)
        self.assertFalse(state.retract_demo)
        with patch.object(bridge_pmem, '_run', return_value={'ok': True}):
            paths = {Path(state.db_path(ns, user)) for ns in ('one', 'two') for user in ('a', 'b')}
        self.assertEqual(len(paths), 4)
        self.assertEqual(len({p.parent for p in paths}), 2)
        self.assertTrue(all(p.is_relative_to(self.root.resolve()) for p in paths))


if __name__ == '__main__':
    unittest.main()
