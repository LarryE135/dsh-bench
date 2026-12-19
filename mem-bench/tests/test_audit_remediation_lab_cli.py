"""Regression tests for the v0.2.8 Lab CLI audit findings ML-01/ML-02."""
from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

from examples.indexed_memory import IndexedMemory
from harness.lab_protocol import execute_pair, plan
from harness.lifecycle import run_lifecycle_audit


class ExitZeroAdapter(IndexedMemory):
    def metadata(self):
        return replace(super().metadata(), plugin_id="exit-zero-adapter")

    def retrieve(self, *args, **kwargs):
        raise SystemExit(0)


class LabSystemExitRegression(unittest.TestCase):
    def test_execute_pair_records_system_exit_as_execution_error(self):
        workload = plan(20261212, [0], [64])
        script = workload["scripts"][0]
        result = execute_pair(ExitZeroAdapter(), script, 64)
        self.assertEqual(result["error"]["type"], "SystemExit")
        self.assertFalse(result["error"]["interrupted"])

    def test_lifecycle_capture_errors_records_system_exit(self):
        result = run_lifecycle_audit(ExitZeroAdapter(), cases=1, budget=64, capture_errors=True)
        self.assertFalse(result["passed"])
        self.assertEqual(result["execution_error"], "SystemExit")
        self.assertFalse(result["interrupted"])

    def test_cli_lab_system_exit_is_nonzero_and_publishes_error_report(self):
        import cli
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "lab"
            rc = cli.main(["lab", "--adapter", "tests.test_audit_remediation_lab_cli:ExitZeroAdapter",
                           "--case", "0", "--budgets", "64", "--strict", "--runs-dir", str(out)])
            self.assertNotEqual(rc, 0)
            report = json.loads((out / "lab.json").read_text(encoding="utf-8"))
            self.assertEqual(report["state"], "error")
            self.assertEqual(report["targets"][0]["summary"]["execution_errors"], 1)
            self.assertEqual(report["targets"][0]["pairs"][0]["error"]["type"], "SystemExit")
            self.assertTrue((out / "index.html").is_file())

    def test_cli_lifecycle_system_exit_is_nonzero_and_recorded(self):
        import cli
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "life"
            rc = cli.main(["lifecycle-audit", "--adapter", "tests.test_audit_remediation_lab_cli:ExitZeroAdapter",
                           "--cases", "1", "--budget", "64", "--runs-dir", str(out)])
            self.assertNotEqual(rc, 0)
            payload = json.loads((out / "lifecycle_audit.json").read_text(encoding="utf-8"))
            self.assertEqual(payload["results"][0]["execution_error"], "SystemExit")

    def test_full_audit_system_exit_is_nonzero_and_recorded(self):
        import cli
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "full"
            rc = cli.main(["full-audit", "--adapter", "tests.test_audit_remediation_lab_cli:ExitZeroAdapter",
                           "--runs-dir", str(out)])
            self.assertNotEqual(rc, 0)
            payload = json.loads((out / "diagnostic_scorecard.json").read_text(encoding="utf-8"))
            row = payload["plugin_audits"][0]
            self.assertIn("lifecycle", row["execution_errors"])


class DiagnosticRunsDirRegression(unittest.TestCase):
    def test_nonempty_explicit_runs_dir_is_rejected_without_overwrite(self):
        import cli
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "occupied"
            out.mkdir()
            sentinel = out / "keep.txt"
            sentinel.write_text("keep", encoding="utf-8")
            self.assertEqual(cli.main(["lifecycle-audit", "--runs-dir", str(out)]), 2)
            self.assertEqual(cli.main(["full-audit", "--runs-dir", str(out)]), 2)
            self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep")
            self.assertFalse((out / "lifecycle_audit.json").exists())
            self.assertFalse((out / "diagnostic_scorecard.json").exists())

    def test_protected_directory_is_rejected(self):
        import cli
        datasets = cli.ROOT / "datasets"
        before = sorted(p.name for p in datasets.iterdir())
        self.assertEqual(cli.main(["lifecycle-audit", "--runs-dir", str(datasets)]), 2)
        self.assertEqual(cli.main(["full-audit", "--runs-dir", str(datasets / "nested")]), 2)
        self.assertEqual(sorted(p.name for p in datasets.iterdir()), before)
        self.assertFalse((datasets / "lifecycle_audit.json").exists())
        self.assertFalse((datasets / "nested").exists())

    def test_empty_explicit_directory_is_claimable(self):
        import cli
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fresh"
            out.mkdir()
            path, marker = cli._reserve_diagnostic_dir(out)
            self.assertEqual(path, out.resolve())
            self.assertIsNotNone(marker)
            self.assertTrue(marker.is_file())
            marker.unlink()


class AuditDatasetQualificationRegression(unittest.TestCase):
    def test_public_dataset_is_structure_only_and_nonzero_by_default(self):
        import cli, io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["audit-dataset"])
        self.assertEqual(rc, 1)
        self.assertIn("STRUCTURE-ONLY", buf.getvalue())
        self.assertIn("qualification_status=structure_only", buf.getvalue())
        self.assertIn("formal_independence_ready=False", buf.getvalue())

    def test_structure_only_flag_is_an_explicit_nonformal_compatibility_path(self):
        import cli, io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(["audit-dataset", "--structure-only"])
        self.assertEqual(rc, 0)
        self.assertIn("STRUCTURE-ONLY", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
