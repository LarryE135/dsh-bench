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
import bridge_pmem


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

    def test_boundary_finding_is_distinct_from_incomplete_data(self):
        folder = self.root / 'candidate-toy' / 'run_1'
        folder.mkdir(parents=True)
        for suite, (subject, size) in audit_run.SUITES.items():
            rows = [{'qid': f'toy_{i}', 'chunks': [{'subject_id': subject}]} for i in range(size)]
            if size == 1:
                rows[0]['chunks'][0]['subject_id'] = 'someone_else'
            path = folder / (suite + '__02_retrievals.jsonl')
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8')
        code, report = self.audit()
        self.assertEqual(code, 0)
        self.assertEqual(report['risk_status'], 'boundary_risk')
        self.assertEqual(report['boundary_finding_count'], 1)
        self.assertEqual(report['stats']['runs_complete_50q'], 1)
        (self.root / 'candidate-toy' / 'run_2').mkdir()
        self.assertEqual(self.audit()[0], 1)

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
