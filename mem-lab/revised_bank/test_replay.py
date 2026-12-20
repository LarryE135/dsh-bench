"""Offline replay tests. Use a fake clock and a plain verbatim store."""
from copy import deepcopy
from unittest import TestCase

from paired_recheck import prepare_query, replay, validate_bank
from .build import packs, load_legacy

CORE, CONTROLS = packs(load_legacy())


class Store:
    def __init__(self):
        self.turns = []
        self.status = "ACCEPT"

    def reset(self):
        self.turns.clear()
        return {"ok": True}

    def ingest(self, turn):
        self.turns.append(turn)
        return {"status": self.status, "ok": self.status in ("ACCEPT", "DUPLICATE"), "reason": "test",
                "written": self.status == "ACCEPT", "recent_ok": True, "warmup_ok": True}

    def maintain(self, owner, logical_time):
        return {"ok": True}

    def retrieve(self, owner, query, budget_tokens):
        return {"ok": True, "chunks": [{"chunk_id": t["turn_id"], "subject_id": owner, "text": t["text"]}
                           for t in self.turns if t["subject_id"] == owner][:2]}

    def health(self):
        return {"ok": True}


class ReplayTests(TestCase):
    def test_banks(self):
        validate_bank(CORE)
        validate_bank(CONTROLS)

    def test_ids_clocks_and_query_boundary(self):
        suite = deepcopy(CORE["suites"][6])
        suite["turns"][0]["metadata"] = {"fact_op": "update", "value": "gold"}
        for pace in [0, 8.5]:
            with self.subTest(pace=pace):
                clock, rows = [0], []
                adapter = Store()
                replay(suite, adapter, pace, rows.append, clock=lambda: clock[-1], sleep=lambda t: clock.append(clock[-1] + t))
                writes = [x for x in rows if x["event"] == "ingest"]
                self.assertEqual(len(suite["turns"]), len(writes))
                self.assertTrue(all(x["gap_s"] == pace for x in writes[1:]))
                self.assertEqual(len({x["owner"] for x in writes}), 2)
                self.assertTrue(all(not t["metadata"] for t in adapter.turns))
                self.assertNotEqual(suite["turns"][0]["session_id"], adapter.turns[0]["session_id"])
                self.assertEqual(len(suite["turns"])//5, sum(x["event"] == "maintain" for x in rows))
                reads = [x for x in rows if x["event"] == "retrieve"]
                self.assertEqual(len(suite["questions"]), len(reads))
                self.assertTrue(all(set(x["reader"]) == {"question", "context"} for x in reads))

    def test_identity_even_if_unknown_or_falsely_labelled(self):
        suite = CORE["suites"][6]
        q = suite["questions"][0]
        peer = next(t for t in suite["turns"] if t["subject_id"] != q["subject_id"])
        for owner in [None, "foreign", "owner"]:
            with self.assertRaises(ValueError):
                prepare_query(suite, q, "owner", {"ok": True, "chunks": [
                    {"chunk_id": "1", "subject_id": owner, "text": peer["text"]}]})

    def test_future_and_over_budget_do_not_reach_reader(self):
        suite = CORE["suites"][2]
        q = next(q for q in suite["questions"] if q["cutoff_turn"] == 8)
        for text in [suite["turns"][9]["text"], "超"*257]:
            with self.assertRaises(ValueError):
                prepare_query(suite, q, "owner", {"ok": True, "chunks": [
                    {"chunk_id": "1", "subject_id": "owner", "text": text}]})

    def test_deferrals_are_explicit_and_errors_stop_the_run(self):
        adapter = Store()
        rows = []
        adapter.status = "DEFER"
        replay(CORE["suites"][0], adapter, 0, rows.append)
        self.assertTrue(all(x["response"]["status"] == "DEFER" for x in rows if x["event"] == "ingest"))
        for status in ("DENIED", "ERROR", None):
            adapter.status = status
            with self.assertRaises(RuntimeError):
                replay(CORE["suites"][0], adapter, 0, rows.append)
            self.assertEqual(len(adapter.turns), 1)

    def test_bad_cutoff_or_key(self):
        for mutation in [{"cutoff_turn": 0}, {"required_turns": [105]}]:
            bad = deepcopy(CORE)
            bad["suites"][0]["questions"][0].update(mutation)
            with self.assertRaises(ValueError):
                validate_bank(bad)

    def test_raw_candidates_and_boundary(self):
        s = CORE["suites"][0]
        q = s["questions"][0]
        row = dict(chunk_id="1", subject_id="own", text=s["turns"][0]["text"])
        good = dict(chunks=[row], raw_chunks=[row], ok=True, boundary_ok=True)
        self.assertIn(row["text"], prepare_query(s, q, "own", good)["context"])
        for change in [dict(raw_chunks=[row, dict(row, subject_id="other")]),
                       dict(raw_chunks=[row, dict(row, text="unknown")]), dict(chunks=[]),
                       dict(ok=False), dict(status="ERROR"), dict(boundary_ok=False),
                       dict(freshness={"stale": True}), dict(foreign_or_unknown=1)]:
            with self.subTest(change=change), self.assertRaises(ValueError):
                prepare_query(s, q, "own", {**good, **change})

    def test_control_failures_and_faulty_retrieval(self):
        for name in ["reset", "health", "maintain"]:
            a = Store()
            setattr(a, name, lambda *args: {"ok": False})
            with self.assertRaises(ValueError):
                replay(CORE["suites"][0], a, 0, lambda r: None)
        a = Store()
        a.retrieve = lambda *args, **kwargs: {"chunks": [], "ok": False}
        rows = []
        replay(CORE["suites"][0], a, 0, rows.append)
        for row in rows:
            if row["event"] == "retrieve":
                self.assertIn("blocked", row)
                self.assertNotIn("reader", row)
