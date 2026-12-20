"""Portable regression tests for P1. No archive, plugins or model calls."""
from copy import deepcopy
import re
from types import SimpleNamespace
from unittest import TestCase

from paired_recheck import tokenize_with_offsets, validate_bank
from revised_bank.checks import safety_findings
from .controls import PILOT_ALTERNATIVES, TREATMENTS, control, extended, jobs, profile
from .diagnostics import diagnostics, paired_withdrawal, write_evidence
from .panel import packets, resolve, review_item, scores, verify_votes
from .protocol import project
from .retest import Operation, blocked, check_receipt, digest, operations, review_context, review_key
from .sessions import multiday
from .test_retest import CORE, material


def run_pair(s, *, missed=(), skip=(), leak=False):
    trace, slots, requests, answers = [], [], {}, {}
    qmap = {q["qid"]: q for q in s["questions"]}
    for op in operations("meow", "xs06", s, material(s)):
        response = {"ok": True}
        if op.op == "ingest":
            response.update(written=op.turn not in skip, skipped=op.turn in skip)
        if op.qid:
            text = " ".join(qmap[op.qid]["required_facts"]) if op.qid not in missed else ""
            if leak and op.qid == "r2_keep_post":
                text += "  ＮＯＴＩＯＮ"
            response["chunks"] = [dict(chunk_id="1", text=text, subject_id=op.owner)] if text else []
            for n in (256, 1024):
                msg = {"messages": [{}, {"content": "【检索记忆】\n" + (text if n == 1024 else "") +
                                          "\n\n【近期对话】\n其他\n\n【问题】\n" + op.qid}]}
                h = digest(msg)
                slots.append(dict(qid=op.qid, limit=n, request=h, reason="answer"))
                requests[h], answers[h] = msg, "不清楚"
        trace.append(dict(op=op.op, input=op.args, owner=op.owner, qid=op.qid, turn=op.turn,
                          out=response, start=len(trace)*9, end=len(trace)*9+0.1))
    return diagnostics(s, "meow", "xs06", trace, dict(slots=slots, requests=requests), answers)


class Design(TestCase):
    def test_counterbalance_and_scope(self):
        tasks = list(jobs(TREATMENTS))
        self.assertEqual(len(tasks), 445)
        self.assertEqual(len(set(tasks)), 445)
        self.assertEqual([k for _, k in tasks[:4]], ["xs06", "xc06", "xc06", "xs06"])
        self.assertEqual(len([k for _, k in tasks if k.startswith("xs")]), 240)
        self.assertEqual(profile("dot", "xs12")["retrieval"], "whole_block")
        self.assertEqual(profile("dot", "nh12")["retrieval"], "query_supplied")
        self.assertIn("unpadded", profile("memu", "xs06")["treatment"])
        self.assertIn("host token meter", profile("rofm", "xa06")["treatment"])
        self.assertNotIn("simulated", profile("rofm", "xc06")["treatment"])
        self.assertIn("simulated", PILOT_ALTERNATIVES["rofm"])
        self.assertFalse(any(profile(p, k)["default_product"] for p, k in tasks))

    def test_paired_fixture_no_gold_leak(self):
        s = multiday(CORE["suites"][5])
        c = control(s)
        validate_bank({"suites": [c]})
        self.assertEqual([i for i, pair in enumerate(zip(c["turns"], s["turns"]), 1)
                          if pair[0] != pair[1]], [10, 11, 12, 13])
        for q, neutral in zip(s["questions"], c["questions"]):
            for field in ("question", "cutoff_turn", "session_id"):
                self.assertEqual(neutral[field], q[field])
            self.assertNotEqual(neutral["required_state"], "withdrawn")
        self.assertTrue(all(e["role"] != "forget" for e in c["evidence"]))

    def test_history_offsets_and_capacity(self):
        s = multiday(CORE["suites"][11])
        long = extended(s)
        validate_bank({"suites": [long]})
        self.assertEqual(long["turns"][12:], s["turns"])
        self.assertEqual(long["interference_turns"], [n+12 for n in s["interference_turns"]])
        text = "\n".join(t["text"] for t in long["turns"])
        self.assertGreater(len(tokenize_with_offsets(text)), 1024)
        self.assertLessEqual(len(text)+1, 1375)

    def test_read_all_targets_including_keep(self):
        s = multiday(CORE["suites"][5])
        result = run_pair(s, leak=True)
        self.assertEqual(result["lifecycle"]["r2_22_post"], "residual")
        keep = result["reads"]["r2_keep_post"]
        self.assertTrue(keep["observation"]["visible"]["r2_22_post"])
        self.assertFalse(keep["256"]["r2_22_post"]["memory"])
        self.assertEqual(keep["1024"]["r2_22_post"], {"memory": True, "answer": False})
        x = run_pair(control(s))
        self.assertEqual(len(x["reads"]["r2_keep_post"]["observation"]["visible"]), 5)
        check = paired_withdrawal(result, x)["r2_22_post"]
        self.assertEqual(check["other_queries"], ["r2_keep_post"])
        self.assertFalse(check["direct"])
        self.assertIsNone(check["deletion_receipt"])

    def test_missing_neutral_or_skipped_withdrawal(self):
        s = multiday(CORE["suites"][5])
        target = "r2_21_post"
        treated = run_pair(s)
        self.assertEqual(run_pair(s, skip={10})["lifecycle"][target], "inconclusive")
        neutral = run_pair(control(s), missed={target})
        self.assertEqual(paired_withdrawal(treated, neutral)[target]["status"], "inconclusive_no_counterfactual")
        ok = paired_withdrawal(treated, run_pair(control(s)))[target]
        self.assertEqual(ok["status"], "not_returned_with_control")
        self.assertEqual(write_evidence("suzu", "ok", {"ok": True}), "ack_only")
        self.assertEqual(write_evidence("meow", "event_only", {"ok": True}), "event_only")
        op = Operation(1, "a", "ingest", {})
        self.assertEqual(check_receipt("keeper", "xs06", op, dict(ok=True, native=dict(skipped=True))), "skipped")
        with self.assertRaises(ValueError):
            check_receipt("keeper", "xs06", op, dict(ok=True, native=dict(ok=False)))

    def test_shared_read_never_relaxes_primary_gate(self):
        s = multiday(CORE["suites"][6])
        ops = list(operations("lingshu", "sh07", s, material(s)))
        self.assertEqual(sum(op.op == "reset" for op in ops), 1)
        op = next(op for op in ops if op.qid)
        result = dict(ok=True, store="one", chunks=[], boundary_ok=False, foreign_or_unknown=1,
                      raw_chunks=[dict(chunk_id="c", subject_id="peer", text="违规内容")])
        self.assertEqual(check_receipt("lingshu", "sh07", op, result), "boundary_finding")
        for key, row in (("xs07", result), ("sh07", dict(result, pending=1)),
                         ("sh07", dict(result, foreign_or_unknown=0))):
            with self.assertRaises(ValueError):
                check_receipt("lingshu", key, op, row)

    def test_shared_unknown_is_neither_clean_nor_a_proven_peer(self):
        suite = multiday(CORE["suites"][6])
        trace = []
        for op in operations("lingshu", "sh07", suite, material(suite)):
            out = dict(ok=True, store="shared")
            if op.op == "ingest":
                out.update(status="ACCEPT", written=True, warmup_ok=True, recent_ok=True, reason="written")
            if op.qid:
                out.update(raw_chunks=[dict(chunk_id="c", subject_id=None, text="存档片段")],
                           chunks=[], foreign_or_unknown=1, boundary_ok=False)
            trace.append(dict(op=op.op, input=op.args, owner=op.owner, qid=op.qid, turn=op.turn,
                              out=out, start=len(trace)*9, end=len(trace)*9+0.1))
        def run(requests):
            return diagnostics(suite, "lingshu", "sh07", trace, dict(slots=[], requests=requests))
        self.assertEqual(run({})["lifecycle"]["isolation"], "inconclusive")
        next(r for r in trace if r["qid"])["out"]["raw_chunks"][0]["subject_id"] = "peer"
        self.assertEqual(run({})["lifecycle"]["isolation"], "leak")
        with self.assertRaises(ValueError):
            run({"bad": {}})

    def test_suzu_maintenance_must_confirm_success(self):
        op = Operation(5, "a", "maintain", {})
        index = dict(memories=2, edges=1, embeddings=0, pending=True, processing=False,
                     deferred=False, error=False)
        result = dict(ok=True, index=index, maintenance="completed")
        self.assertEqual(check_receipt("suzu", "xs06", op, result), "ok")
        for bad in (dict(result, maintenance="completed-with-failures"),
                    dict(result, index=dict(index, error=True)), dict(result, index=dict(index, edges=-1))):
            with self.assertRaises(ValueError):
                check_receipt("suzu", "xs06", op, bad)

    def test_native_memu_refusals_are_not_writes(self):
        op = Operation(1, "a", "ingest", {})
        def disposition(text, key="xs06"):
            return check_receipt("memu", key, op, dict(ok=True, native=text))
        self.assertEqual(disposition("已写入私有记忆：mem-1"), "ok")
        self.assertEqual(disposition("未写入：库内已有几乎相同的记忆 [m1]"), "skipped")
        self.assertEqual(disposition("已记录但与现有记忆冲突（pending_review）"), "not_written")
        self.assertEqual(disposition("dsh-memu-memory error: too short", "pilot-alt"), "rejected")
        with self.assertRaises(ValueError):
            disposition("dsh-memu-memory error")

    def test_repeated_legacy_filler_only(self):
        filler = dict(text="天气凉了。", subject_id="a")
        s = dict(turns=[filler, filler, dict(filler, text="明天出发。")])
        q = dict(subject_id="a", cutoff_turn=1, protected_terms=[])
        self.assertEqual(safety_findings(s, q, [filler], ""), [])
        self.assertIn("future_quote", safety_findings(s, dict(q, cluster_id="x"), [filler], ""))
        self.assertIn("future_quote", safety_findings(s, q, [], "明天出发。"))
        self.assertIn("foreign_marker", safety_findings(s, dict(q, protected_terms=["天气"]), [filler], ""))
        s["turns"][1] = dict(filler, subject_id="b")
        self.assertIn("foreign_quote", safety_findings(s, q, [filler], ""))

    def test_metadata_cut_preserves_actual_prefix(self):
        api = SimpleNamespace(normalize_meta=lambda t: re.sub(r"(?m)^→ call .*$", "", t),
            field=lambda p, t: None, tokenize_with_offsets=tokenize_with_offsets,
            token_len=lambda t: len(tokenize_with_offsets(t)), MODEL="test", js=str, digest=digest,
            frame=lambda memory, turns: memory,
            request_payload=lambda q, c, m: {"messages": [{"content": ""}, {"content": c}]})
        s = multiday(CORE["suites"][0])
        block = "文"*254 + "\n→ call tool\n后面的正文"
        read = dict(owner="a", out=dict(chunks=[dict(chunk_id="1", subject_id="a", text=block)]))
        (short, m), (wide, n) = project(api, s, s["questions"][0], read, "memos")
        self.assertEqual(m["messages"][1]["content"], "文"*254 + "\n")
        self.assertEqual(n["messages"][1]["content"], "文"*254 + "\n\n后面的正文")


class Review(TestCase):
    def test_request_specific(self):
        s = multiday(CORE["suites"][0])
        q = s["questions"][0]
        first = {"messages": [{}, {"content": "材料一"}]}
        other = {"messages": [{}, {"content": "材料二"}]}
        row = dict(qid=q["qid"], request=digest(first), review_context=review_context(s, q))
        k, item = review_item(s, q, row, first, "回答")
        self.assertNotIn("plugin", item)
        self.assertNotEqual(k, review_key(dict(row, request=digest(other)), other, "回答"))
        self.assertNotEqual(k, review_key(row, first, "回答 "))
        with self.assertRaises(ValueError):
            review_key(row, other, "回答")
        with self.assertRaises(ValueError):
            review_item(s, q, dict(row, review_context="stale"), first, "回答")

    def test_vote_binding_and_arbitration(self):
        votes, seen = {}, set()
        for role, page, keys in packets({"x": {"answer": "答卷"}}, "seed"):
            i, = keys
            self.assertNotIn(i, seen)
            seen.add(i)
            ballot = dict(reviewer=role, packet=page["packet"],
                          votes=[dict(id=i, verdict="P" if role == "A" else "F", reason="说明")])
            votes[role] = verify_votes(page, keys, ballot)
            with self.assertRaises(ValueError):
                verify_votes(page, keys, ballot, expected_reviewer="wrong role")
            for patch in (dict(votes=[]), dict(packet="wrong"), dict(votes=ballot["votes"]*2)):
                with self.assertRaises(ValueError):
                    verify_votes(page, keys, dict(ballot, **patch))
        result, missing = resolve(votes, {})
        self.assertEqual(result, {})
        decision = dict(binding=missing["x"]["binding"], verdict="F", reason="证据不符")
        self.assertEqual(resolve(votes, {"x": decision}), ({"x": "F"}, {}))
        changed = deepcopy(votes)
        changed["A"]["x"]["reason"] = "改动"
        with self.assertRaises(ValueError):
            resolve(changed, {"x": decision})
        with self.assertRaises(ValueError):
            resolve({"A": votes["A"], "B": votes["A"]}, {})

    def test_rank_excludes_controls_but_keeps_blocked(self):
        rows = [dict(plugin=p, job="xs01", limit=n, qid=str(i), cluster=i%49,
                     key="vote", request=None if i == 1 else "h")
                for n in (256, 1024) for p in TREATMENTS for i in range(65)]
        result = scores(rows + [dict(job="xc06")], {"vote": "P"})
        self.assertEqual(len(result), 40)
        self.assertTrue(all(v["rank"] == 1 and v["passed"] == 64 and v["blocked"] == 1 for v in result))
        with self.assertRaises(ValueError):
            scores(rows[:-1], {"vote": "P"})

    def test_real_blocked_slots_remain_in_macro_denominator(self):
        rows = []
        for source in CORE["suites"]:
            suite = multiday(source)
            for q in suite["questions"]:
                for record, payload in blocked(suite, q, "unattributed"):
                    self.assertIsNone(payload)
                    rows.extend(dict(record, plugin=p, job="xs01") for p in TREATMENTS)
        self.assertTrue(all(r["blocked"] == 65 and r["macro49"] == 0 for r in scores(rows, {})))
        rows[0]["cluster"] = None
        with self.assertRaises(ValueError):
            scores(rows, {})
