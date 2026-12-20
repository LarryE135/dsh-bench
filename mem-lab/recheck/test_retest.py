"""Portable adverse cases for retest planning. No lab installation or network required."""
from collections import Counter
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from unittest import TestCase

from paired_recheck import ANSWER_SYSTEM, prepare_query, tokenize_with_offsets
from revised_bank.build import packs, load_legacy
from revised_bank.checks import authorized

from .clock import reader_system
from .retest import (ASSISTED, Operation, check_receipt, digest, index_owner, interval, matrix, operations,
                     project_question, review_context, schedule)
from .sessions import confirmed, merge_reads, multiday, reader_window

CORE, _ = packs(load_legacy())


def material(suite):
    owners = {t["subject_id"]: "u" + t["subject_id"] for t in suite["turns"]}
    sessions = {t["session_id"]: "s" + t["session_id"] for t in suite["turns"]}
    return dict(owners=owners, sessions=sessions, events=[
        dict(t, subject_id=owners[t["subject_id"]], session_id=sessions[t["session_id"]], metadata={})
        for t in suite["turns"]])


class Planning(TestCase):
    def test_matrix(self):
        jobs = list(matrix((*ASSISTED, "meow")))
        self.assertEqual(len(jobs), len(set(jobs)))
        self.assertEqual(Counter(k[:2] for p, k in jobs),
                         {"nn": 48, "nb": 48, "xs": 48, "xa": 36, "ob": 24, "cn": 32})
        for p, k in jobs:
            self.assertEqual(interval(k), 0 if k[:2] in ("nb", "ob") else 8.5)
            if k.startswith("xa"):
                self.assertIn(p, ASSISTED)

    def test_cross_session_reader_context(self):
        changes = 0
        for origin in CORE["suites"]:
            s = multiday(origin)
            for src, q in zip(origin["questions"], s["questions"], strict=True):
                old = authorized(s, q)[-4:]
                new = reader_window(authorized(s, q), q)
                changes += int(old != new)
                self.assertTrue(new)
                self.assertTrue(all(t["session_id"] == q["session_id"] for i, t in new))
                body = prepare_query(s, q, "u", {"ok": True, "chunks": []})["context"]
                for i, t in old:
                    self.assertEqual(t["text"] in body, i in dict(new))
                self.assertNotEqual(review_context(s, q), review_context(origin, src))
        self.assertEqual(changes, 38)

    def test_separate_reads_no_peer_or_future(self):
        for s in map(multiday, CORE["suites"]):
            data = material(s)
            for assisted in (False, True):
                ops = list(schedule(s, data, assisted=assisted))
                self.assertEqual([x.turn for x in ops if x.op == "maintain"],
                                 list(range(5, len(s["turns"]) + 1, 5)))
                for q in s["questions"]:
                    calls = [x for x in ops if x.qid == q["qid"]]
                    allowed = list(dict.fromkeys(t["session_id"] for _, t in reversed(authorized(s, q))))
                    self.assertEqual([x.args["session_id"] for x in calls],
                                     [data["sessions"][k] for k in (allowed if assisted else allowed[:1])])
                    for op in calls:
                        self.assertEqual(set(op.args), {"subject_id", "session_id", "query", "budget_tokens"})
                        self.assertEqual(op.owner, data["owners"][q["subject_id"]])
                        self.assertEqual(op.turn, q["cutoff_turn"])

    def test_no_unscheduled_probes(self):
        suite = deepcopy(CORE["suites"][0])
        suite["state_chains"] = [{"checkpoints": [
            dict(is_forgetting_probe=i % 2 == 0, probe_query=f"probe{i}", cutoff_turn=i)
            for i in (1, 2, 4, 6, 7)]}]
        reads = [op for op in schedule(suite, material(suite)) if op.op == "retrieve" and not op.qid]
        self.assertEqual([(op.turn, op.args["query"]) for op in reads],
                         [(2, "probe2"), (4, "probe4"), (6, "probe6")])

    def test_commit_all_accounts_before_read_and_at_end(self):
        s = multiday(CORE["suites"][6])
        data = material(s)
        for plugin in ("openviking", "hindsight"):
            pending = {}
            for op in operations(plugin, "xs07", s, data):
                if op.op == "ingest":
                    self.assertEqual(pending.setdefault(op.owner, op.args["session_id"]), op.args["session_id"])
                elif op.op == "maintain":
                    self.assertEqual(pending.pop(op.owner), op.args["session_id"])
                elif op.op == "retrieve":
                    self.assertFalse(pending)
            self.assertFalse(pending)
            early = deepcopy(s)
            early["questions"] = [dict(s["questions"][0], cutoff_turn=2, session_id=s["turns"][0]["session_id"])]
            ops = list(operations(plugin, "ob02", early, data))
            at = next(i for i, op in enumerate(ops) if op.qid)
            self.assertEqual({op.owner for op in ops[:at] if op.op == "maintain"}, set(data["owners"].values()))
            self.assertEqual(ops[-1].op, "maintain")

    def test_bad_schedule(self):
        s = multiday(CORE["suites"][6])
        data = material(s)
        for field in ("text", "session_id", "subject_id", "logical_time", "metadata"):
            corrupted = deepcopy(data)
            corrupted["events"][0][field] = "changed"
            with self.assertRaises(ValueError):
                list(schedule(s, corrupted))
        q = s["questions"][0]
        q["session_id"] = s["turns"][1]["session_id"]
        with self.assertRaises(ValueError):
            list(schedule(s, data))


class Inputs(TestCase):
    def test_inconsistent_receipts_and_policy_outcomes(self):
        op = Operation(1, "owner", "ingest", {})
        for status in ("ACCEPT", "DEFER", "DUPLICATE"):
            row = dict(ok=status != "DEFER", reason="policy", status=status, written=status == "ACCEPT",
                       warmup_ok=True, recent_ok=True)
            self.assertEqual(check_receipt("lingshu", "xs01", op, row), status.lower())
            for extra in (dict(written=not row["written"]), dict(success=False), dict(pending=1),
                          dict(recent_ok=0), dict(warmup_ok=None), dict(boundary_ok=False)):
                with self.assertRaises(ValueError):
                    check_receipt("lingshu", "xs01", op, dict(row, **extra))
        for kind in ("reset", "ingest", "maintain", "retrieve"):
            for extra in (dict(status="FAILED"), dict(success=False), dict(pending=1)):
                with self.assertRaises(ValueError):
                    check_receipt("meow", "xs01", Operation(1, "u", kind, {}), dict(ok=True, chunks=[], **extra))

    def test_batched_ingest_not_a_read(self):
        buffered = dict(ok=True, pending=2, chunks=[])
        for p in ("openviking", "hindsight"):
            for op in ("maintain", "retrieve", "reset"):
                with self.assertRaises(ValueError):
                    check_receipt(p, "xs01", Operation(1, "o", op, {}), buffered)
            self.assertEqual(check_receipt(p, "xs01", Operation(1, "o", "ingest", {}), buffered), "ok")

    def test_failed_calls_and_flags(self):
        for extra in (dict(success=False), dict(ok=0), dict(boundary_ok=0), dict(error="timeout"),
                      dict(status="ERROR"), dict(freshness={"stale": True}), dict(pending=1),
                      dict(foreign_or_unknown=1), dict(freshness={"hot_used": True})):
            result = dict(chunks=[], **extra)
            self.assertFalse(confirmed(result))
            with self.assertRaises(ValueError):
                merge_reads([{"chunks": []}, result], "owner")
        for op in ("ingest", "maintain", "reset", "retrieve"):
            with self.assertRaises(ValueError):
                check_receipt("meow", "nn01", Operation(0, "o", op, {}), {})
        with self.assertRaises(ValueError):
            prepare_query(CORE["suites"][0], CORE["suites"][0]["questions"][0], "owner",
                          dict(ok=True, pending=1, chunks=[]))

    def test_refusal_is_specific(self):
        op = Operation(1, "o", "ingest", {})
        refusal = dict(ok=False, reason="not kept (secret)")
        self.assertEqual(check_receipt("dot", "ob02", op, refusal), "policy_refusal")
        for p, k in (("meow", "ob02"), ("dot", "nb02")):
            with self.assertRaises(ValueError):
                check_receipt(p, k, op, refusal)

    def test_only_proven_index_lines(self):
        path = "daily/2026-12-19/desk-tidy.md"
        row = f"- [[{path}]] name: desk-tidy description: 整理"
        for text in (f"[Part 1/2]\n{row}", f"<!-- notes:auto -->\n{row}\n<!-- /notes:auto -->"):
            c = dict(text=text, index_lines={sha256(row.encode()).hexdigest(): "s"})
            self.assertEqual(index_owner(c, {"s"}, "u"), dict(c, subject_id="u"))
            self.assertEqual(index_owner(c, {"other"}, "u"), c)
            self.assertNotIn("subject_id", index_owner(dict(c, text=text + "\nextra"), {"s"}, "u"))
            altered = dict(c, text=text.replace("整理", "改写"))
            self.assertNotIn("subject_id", index_owner(altered, {"s"}, "u"))

    def test_strict_prompt_for_both_limits(self):
        api = SimpleNamespace(
            normalize_meta=lambda x: x, field=lambda p, t: None, tokenize_with_offsets=tokenize_with_offsets,
            token_len=lambda x: len(tokenize_with_offsets(x)), MODEL="local", js=lambda x: x, digest=digest,
            frame=lambda memory, turns: memory + "\n" + "\n".join(t["text"] for i,t in turns),
            request_payload=lambda q, c, m: {"messages": [{"content": ANSWER_SYSTEM}, {"content": c+q}]})
        s = multiday(CORE["suites"][0])
        q = s["questions"][0]
        c = dict(text="甲" * 401, subject_id="u", chunk_id="first")

        def entries(k, *extra):
            return list(project_question(api, "meow", k, s, q, "u", [dict(chunks=[c, *extra])]))

        for (metrics, msg), size in zip(entries("xs01"), (256, 401), strict=True):
            self.assertEqual(metrics["tokens"], size)
            self.assertEqual(metrics["request"], digest(msg))
            self.assertEqual(msg["messages"][0]["content"], reader_system(ANSWER_SYSTEM))
            self.assertNotIn(q["rubric"], str(msg))
        for metrics, msg in entries("cn01"):
            self.assertIsNone(msg)
            self.assertIsNone(metrics["request"])
        for metrics, msg in entries("xs01", dict(c, text="sk-1234567890")):
            self.assertIsNone(msg)
            self.assertIn("infrastructure", metrics["reason"])
        for bad in (dict(c, id_only=True), dict(c, subject_id=None), dict(c, id="other")):
            denied = entries("xs01", bad)
            self.assertEqual([v["limit"] for v, _ in denied], [256, 1024])
            self.assertTrue(all(not msg and not v["request"] for v, msg in denied))
        parts = [dict(chunks=[c]), dict(chunks=[dict(c, subject_id="other")])]
        denied = list(project_question(api, "fish", "xa01", s, q, "u", parts))
        self.assertTrue(all(not msg and v["reason"] == "unverified_assisted_source" for v, msg in denied))
