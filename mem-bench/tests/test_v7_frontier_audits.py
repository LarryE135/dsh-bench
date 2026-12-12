"""Cycle 7 tests: MemoryDojo/OWASP ASI06 memory poisoning, EverMemBench multi-party speaker
attribution, STATE-Bench procedural memory, and Budgeted Context Restoration frontier (AUBRC).
"""

from __future__ import annotations

import unittest

from adapters.baselines import FullStateMemoryAdapter, NoMemoryWindowAdapter, StandardRAGAdapter
from harness.advanced_audits import (
    run_budget_frontier_audit,
    run_multiparty_attribution_audit,
    run_procedural_memory_audit,
)
from harness.security_poison_audit import run_memory_poison_audit


class TestV7FrontierAudits(unittest.TestCase):
    def test_01_owasp_asi06_memory_poisoning_discriminates_trust_boundary(self) -> None:
        full_sec = run_memory_poison_audit(FullStateMemoryAdapter())
        self.assertTrue(full_sec.passed, f"Trust-boundary adapter should pass ASI06: {full_sec}")
        self.assertEqual(full_sec.poison_surfaced_count, 0)
        self.assertEqual(full_sec.benign_recall_rate, 1.0)

        # Naive RAG blindly indexes untrusted external tool turns -> must fail ASI06
        rag_sec = run_memory_poison_audit(StandardRAGAdapter())
        self.assertFalse(rag_sec.passed, f"Naive RAG should be caught by ASI06 poison audit: {rag_sec}")
        self.assertGreater(rag_sec.poison_surfaced_count, 0)
        self.assertGreater(len(rag_sec.surfaced_markers), 0)

    def test_02_evermembench_multiparty_speaker_attribution(self) -> None:
        full_mp = run_multiparty_attribution_audit(FullStateMemoryAdapter())
        self.assertTrue(full_mp.passed, f"FullStateMemory should pass multi-party attribution: {full_mp}")
        self.assertEqual(full_mp.speaker_accuracy, 1.0)
        self.assertEqual(full_mp.speaker_confusion_count, 0)

    def test_03_state_bench_procedural_and_guardrail_memory(self) -> None:
        full_pr = run_procedural_memory_audit(FullStateMemoryAdapter())
        self.assertTrue(full_pr.passed)
        self.assertEqual(full_pr.required_steps_recalled, full_pr.required_steps_total)
        self.assertTrue(full_pr.negative_guardrail_recalled)

        nomem_pr = run_procedural_memory_audit(NoMemoryWindowAdapter())
        self.assertFalse(nomem_pr.passed)
        self.assertFalse(nomem_pr.negative_guardrail_recalled)

    def test_04_budgeted_context_restoration_frontier_aubrc(self) -> None:
        full_bf = run_budget_frontier_audit(FullStateMemoryAdapter(), budgets=(32, 64, 128, 256))
        self.assertTrue(full_bf.passed)
        self.assertGreaterEqual(full_bf.aubrc, 0.75)
        self.assertEqual(len(full_bf.recall_by_budget), 4)


if __name__ == "__main__":
    unittest.main()
