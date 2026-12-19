"""Portable checks. No installed DSH or archived runs required."""
import hashlib
import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

from lingshu.bridge import Session
from paired_recheck import prepare_query, replay, tokenize_with_offsets, validate_bank
from revised_bank.build import load_legacy, packs
from revised_bank.test_replay import Store
from .clock import CLOCK_RULE, reader_system
from .notes import authenticate_page
from .protocol import FORBIDDEN_INFRA, TIME_POLICY, project
from .sessions import merge_reads, multiday

CORE, _ = packs(load_legacy())


class Sessions(unittest.TestCase):
    def test_dates_and_evidence(self):
        original = deepcopy(CORE)
        revised = {"suites": [multiday(s) for s in CORE["suites"]]}
        validate_bank(revised)
        self.assertEqual(CORE, original)
        self.assertEqual(65, sum(len(s["questions"]) for s in revised["suites"]))
        for s, old in zip(revised["suites"], CORE["suites"]):
            self.assertEqual(s["evidence"], old["evidence"])
            self.assertEqual([t["text"] for t in s["turns"]], [t["text"] for t in old["turns"]])
            for q, before in zip(s["questions"], old["questions"]):
                self.assertEqual({**before, "session_id": q["session_id"]}, q)
                at = next(t for t in reversed(s["turns"][:q["cutoff_turn"]]) if t["subject_id"] == q["subject_id"])
                for n in q["required_turns"]:
                    turn = s["turns"][n-1]
                    self.assertEqual(turn["subject_id"], q["subject_id"])
                    self.assertNotEqual(turn["session_id"], q["session_id"])
                    self.assertLess(turn["logical_time"][:10], at["logical_time"][:10])

    def test_route_can_return_to_earlier_session(self):
        s = multiday(CORE["suites"][0])
        q = s["questions"][0]
        q["session_id"] = s["turns"][0]["session_id"]
        store, rows = Store(), []
        store.retrieve = Mock(return_value={"ok": True, "chunks": []})
        replay(s, store, 0, rows.append)
        sid = store.retrieve.call_args_list[0].kwargs["session_id"]
        self.assertEqual(sid, store.turns[0]["session_id"])
        self.assertNotEqual(sid, store.turns[q["cutoff_turn"]-1]["session_id"])
        item = next(x for x in rows if x["event"] == "retrieve")
        self.assertIn(CLOCK_RULE, item["reader_system"])
        self.assertNotIn(q["rubric"], str(item["reader"]))

    def test_cross_owner_session_blocked(self):
        s = multiday(CORE["suites"][6])
        q = s["questions"][0]
        q["session_id"] = next(t for t in s["turns"] if t["subject_id"] != q["subject_id"])["session_id"]
        with self.assertRaises(ValueError):
            validate_bank({"suites": [s]})
        with self.assertRaises(ValueError):
            replay(s, Store(), 0, lambda row: None)

    def test_explicit_session_in_loopback(self):
        adapter = Mock()
        adapter.reset.return_value = {"ok": True}
        adapter.retrieve.return_value = {"ok": True, "boundary_ok": True, "chunks": []}
        host = Session(adapter)
        args = dict(namespace="n", subject_id="u", session_id="s1")
        host.request("/reset", args)
        host.request("/maintain", dict(args, logical_time=1))
        host.request("/retrieve", dict(args, query="q", budget_tokens=256))
        adapter.maintain.assert_called_once_with("u", 1, session_id="s1")
        adapter.retrieve.assert_called_once_with("u", "q", 256, session_id="s1")

    def test_interleaving_no_cherry_picking(self):
        chunks = [dict(subject_id="u", text=str(i)) for i in range(4)]
        inputs = [dict(chunks=chunks[:3]), dict(chunks=chunks[3:])]
        self.assertEqual([x["text"] for x in merge_reads(inputs, "u")], ["0", "3", "1", "2"])
        for bad in [dict(ok=False), dict(pending=1, chunks=[]), dict(chunks=[{}]),
                    dict(boundary_ok=False, chunks=[]), dict(foreign_or_unknown=1, chunks=[]),
                    dict(chunks=[dict(subject_id="other")])]:
            with self.assertRaises(ValueError):
                merge_reads([*inputs, bad], "u")


class Gates(unittest.TestCase):
    def test_key_prefix(self):
        for safe in ["desk-tidy-bakery-log-compaction-chat.md", "TASK-abcdefghijkl.md"]:
            self.assertIsNone(FORBIDDEN_INFRA.search(safe))
        for unsafe in ["sk-1234567890", "授权SK-Ab123456_78", "key=sk-proj-a23_b56789",
                       "desk-long-enough-words sk-abc1234567", "F:\\Users\\a", "https://example.test"]:
            self.assertIsNotNone(FORBIDDEN_INFRA.search(unsafe))

    def test_split_pages_never_fill_or_ignore_unproven_lines(self):
        line = "- [[daily/2026-12-19/desk-tidy.md]] name: desk-tidy description: 整理桌面"
        raw = "[Part 1/2]\n\n" + line
        proof = lambda path, text: {"source": "prior_snapshot"} if line == text else None
        self.assertEqual(len(authenticate_page(raw, proof)), 1)
        for text in [raw + "\nunknown", raw.replace("1/2", "3/2"), raw.replace("desk-tidy.md", "../x.md"),
                     raw + "\n" + line.replace("桌面", "电脑"), raw.replace("desk-tidy.md", "mismatch.md")]:
            self.assertIsNone(authenticate_page(text, proof))

    def test_pack_before_redaction_and_gate_every_candidate(self):
        s = CORE["suites"][0]
        q = s["questions"][0]
        txt = s["turns"][q["required_turns"][0] - 1]["text"]
        prefix = "注" * 256
        api = SimpleNamespace(
            normalize_meta=lambda x: x.removeprefix(prefix), field=lambda a, s: None,
            tokenize_with_offsets=tokenize_with_offsets, token_len=lambda x: len(tokenize_with_offsets(x)),
            frame=lambda memory, turns: memory, MODEL="test", js=json.dumps,
            digest=lambda x: hashlib.sha256(x.encode()).hexdigest(),
            request_payload=lambda question, context, model: {"messages": [
                {"content": ""}, {"content": context + "\n" + question}]})

        def run(*extra):
            first = dict(subject_id="u", text=prefix+txt, chunk_id="1")
            return list(project(api, s, q, dict(owner="u", out=dict(chunks=[first, *extra])), "meow"))

        (short, m), (wide, other) = run()
        self.assertEqual((short["memory_exact"], wide["memory_exact"]), (0, 1))
        self.assertNotEqual(short["request"], wide["request"])
        self.assertEqual(m["messages"][0]["content"], TIME_POLICY)
        self.assertEqual(reader_system(""), TIME_POLICY + CLOCK_RULE)
        self.assertNotIn(q["rubric"], str(other))
        for out in (None, dict(chunks=[], success=False), dict(ok=True, status="FAILED", chunks=[]),
                    dict(chunks=[], freshness={"stale": True})):
            self.assertTrue(all(msg is None for row, msg in project(api, s, q, dict(owner="u", out=out), "meow")))
        for bad in [dict(subject_id="u", text="sk-1234567890", chunk_id="2"),
                    dict(subject_id="v", text=txt, chunk_id="2"), {}, dict(text=txt, chunk_id="3")]:
            self.assertTrue(all(msg is None for row, msg in run(bad)))

    def test_secret_beyond_cut_is_still_blocked(self):
        s = deepcopy(CORE["suites"][0])
        text = "开" * 300 + " sk-1234567890"
        s["turns"][0]["text"] = text
        chunk = dict(chunk_id="c", subject_id="u", text=text)
        result = dict(ok=True, raw_chunks=[chunk], chunks=[dict(chunk, text=text[:256])])
        with self.assertRaisesRegex(ValueError, "Unsafe retrieval"):
            prepare_query(s, s["questions"][0], "u", result)
