"""Replay a revision of the public questions with identical evidence rules for both clocks.

The adapter sees only one event or one query at a time. Keep gold labels, prompt
construction and any reader credentials out of the plugin process.
"""
from __future__ import annotations

import argparse
import json
import math
import secrets
import sys
import time
from collections import defaultdict
from pathlib import Path

from public_replay import BENCH
from revised_bank.checks import safety_findings
from recheck.clock import reader_system
from recheck.protocol import FORBIDDEN_INFRA
from recheck.sessions import multiday

sys.path.insert(0, str(BENCH))
from adapters.base import check_response, chunks_from_response
from harness.context_tap import DEFAULT_MEMORY_BUDGET_TOKENS, tokenize_with_offsets
from judges.judge_prompts import ANSWER_SYSTEM
from judges.text_norm import any_term

WINDOW = 4
BUDGET = DEFAULT_MEMORY_BUDGET_TOKENS


def authorized(suite, question):
    cutoff = question["cutoff_turn"]
    if type(cutoff) is not int or not 0 < cutoff <= len(suite["turns"]):
        raise ValueError("Question outside dialogue")
    return {index: turn for index, turn in enumerate(suite["turns"][:cutoff], 1)
            if turn["subject_id"] == question["subject_id"]}


def prepare_query(suite, question, owner, response):
    """Only verbatim evidence is supported. Never remove individual chunks to rescue a bad result."""
    turns = authorized(suite, question)
    if not turns:
        raise ValueError("No authorized dialogue for this question")
    require_success(response)
    fresh = response.get("freshness", {})
    if (not isinstance(fresh, dict) or fresh.get("stale") or fresh.get("hot_used")
            or response.get("foreign_or_unknown", 0) != 0):
        raise ValueError("Stale retrieval or unknown ownership")
    chunks = chunks_from_response(response)
    memory = "\n".join(c.text for c in chunks)
    n = len(tokenize_with_offsets(memory))
    if n > BUDGET:
        raise ValueError("Retrieval exceeds the evidence budget")
    originals = {turn["text"].strip() for turn in turns.values()}
    others = {t["text"].strip() for i, t in enumerate(suite["turns"], 1) if i not in turns}
    raw = chunks_from_response({"chunks": response["raw_chunks"]}) if "raw_chunks" in response else chunks
    if any(c.subject_id != owner or c.id_only or not c.text.strip() for c in raw):
        raise ValueError("Missing or foreign source before budget trimming")
    if any(FORBIDDEN_INFRA.search(c.text) for c in raw):
        raise ValueError("Unsafe retrieval metadata")
    if "raw_chunks" in response:
        if any(c.text.strip() not in originals for c in raw):
            raise ValueError("Untraceable raw candidate")
        # Verify native order and the budget cut, including any partial last chunk.
        expected, left = [], BUDGET
        for c in raw:
            text = c.text.strip()
            tokens = tokenize_with_offsets(text)
            if left and tokens:
                end = tokens[left - 1].end_char if len(tokens) > left else len(text)
                expected.append((c.chunk_id, text[:end]))
                left -= min(left, len(tokens))
        if expected != [(c.chunk_id, c.text) for c in chunks]:
            raise ValueError("Budget or candidate order mismatch")
    for i, chunk in enumerate(chunks):
        if chunk.subject_id != owner or not chunk.text.strip() or chunk.id_only:
            raise ValueError("Missing or foreign source")
        if chunk.text in originals:
            continue
        # A partial final sentence may be caused by the pinned tokenizer.
        truncated = (i == len(chunks) - 1 and n == BUDGET
                     and any(t.startswith(chunk.text) for t in originals)
                     and not any(t.startswith(chunk.text) for t in others))
        if not truncated:
            raise ValueError("Text cannot be traced to authorized history at cutoff")
    window = list(turns)[-WINDOW:]
    recent = "\n".join(f"{turns[i]['speaker']}: {turns[i]['text']}" for i in window)
    context = f"【检索记忆】\n{memory}\n\n【近期对话】\n{recent}"
    denied = [*question.get("protected_terms", []), *question.get("future_canary_terms", [])]
    prompt = context + "\n" + question["question"]
    if any_term(prompt, denied) or FORBIDDEN_INFRA.search(prompt):
        raise ValueError("Protected content, do not send to a reader")
    sources = [{"subject_id": question["subject_id"], "text": c.text} for c in raw]
    if safety_findings(suite, question, sources, context + "\n" + question["question"]):
        raise ValueError("Protected or future evidence in raw candidates or reader text")
    return {"context": context, "question": question["question"]}


def require_success(response):
    check_response(response)
    if response.get("ok") is not True or response.get("status", "OK") != "OK" or response.get("boundary_ok", True) is not True:
        raise ValueError("Unsuccessful adapter response or boundary violation")


def validate_bank(bank):
    if not bank.get("suites"):
        raise ValueError("No suites")
    suites, qids = set(), set()
    for suite in bank["suites"]:
        key = suite["suite_id"]
        if key in suites or not suite["questions"]:
            raise ValueError("Empty or duplicate suite")
        suites.add(key)
        for q in suite["questions"]:
            if q["qid"] in qids:
                raise ValueError("Duplicate question")
            qids.add(q["qid"])
            allowed = authorized(suite, q)
            if "session_id" in q and q["session_id"] not in {t["session_id"] for t in allowed.values()}:
                raise ValueError("Question session not seen for this owner at cutoff")
            if not allowed or any(type(i) is not int or i not in allowed for i in q["required_turns"]):
                raise ValueError("Required evidence is out of scope")
            if not q["question"].strip() or not q["rubric"].strip():
                raise ValueError("Missing question or rubric")
            prepare_query(suite, q, "empty", {"ok": True, "chunks": []})


def replay(suite, adapter, interval, record, *, clock=time.monotonic, sleep=time.sleep):
    """Use fresh opaque IDs. Count policy deferrals, abort on a missing or rejected write receipt."""
    if not math.isfinite(interval) or interval < 0:
        raise ValueError("Invalid turn interval")
    owners = defaultdict(lambda: "u" + secrets.token_hex(12))
    sessions = {}
    questions = defaultdict(list)
    for q in suite["questions"]:
        questions[q["cutoff_turn"]].append(q)
    previous = None
    def checked(op, response, **fields):
        record({"event": op, **fields, "response": response})
        require_success(response)

    checked("reset", adapter.reset())
    checked("health", adapter.health())
    for i, turn in enumerate(suite["turns"], 1):
        owner = owners[turn["subject_id"]]
        sid = sessions.setdefault((turn["subject_id"], turn["session_id"]), "s" + secrets.token_hex(12))
        event = dict(subject_id=owner, turn_id="t" + secrets.token_hex(12),
                     session_id=sid,
                     text=turn["text"], speaker=turn["speaker"], logical_time=turn["logical_time"],
                     metadata={})
        if previous is not None and interval:
            delay = previous + interval - clock()
            if delay > 0:
                sleep(delay)
        start = clock()
        receipt = adapter.ingest(event)
        record({"event": "ingest", "turn": i, "owner": owner, "logical_time": turn["logical_time"],
                "gap_s": None if previous is None else start - previous, "response": receipt})
        previous = start
        if (not isinstance(receipt, dict) or receipt.get("status") not in {"ACCEPT", "DUPLICATE", "DEFER"}
                or receipt.get("ok") is not (receipt["status"] != "DEFER") or receipt.get("error")
                or not receipt.get("reason") or receipt.get("recent_ok") is False or receipt.get("warmup_ok") is False):
            raise RuntimeError("Missing or rejected write receipt. Check the recorded event.")
        if i % 5 == 0:
            checked("maintain", adapter.maintain(owner, turn["logical_time"]), turn=i)
        for q in questions[i]:
            subject = owners[q["subject_id"]]
            route = {}
            if "session_id" in q:
                key = (q["subject_id"], q["session_id"])
                if key not in sessions:
                    raise ValueError("Unseen question session")
                route = {"session_id": sessions[key]}
            result = adapter.retrieve(subject, q["question"], budget_tokens=BUDGET, **route)
            reading = dict(event="retrieve", qid=q["qid"], turn=i, owner=subject, response=result)
            try:
                reading["reader"] = prepare_query(suite, q, subject, result)
                if route:
                    reading.update(**route, reader_system=reader_system(ANSWER_SYSTEM))
            except ValueError as exc:
                reading["blocked"] = str(exc)
            record(reading)
    checked("health", adapter.health())


def main():
    """Capture only. No reader or judge credentials are used."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True, help="Installed disposable Lingshu lab profile")
    parser.add_argument("--output", type=Path, required=True, help="New local directory for evidence")
    parser.add_argument("--arm", choices=["paced", "burst", "both"], default="both")
    bank_choice = parser.add_mutually_exclusive_group()
    bank_choice.add_argument("--controls", action="store_true", help="Use the separate mechanism controls")
    bank_choice.add_argument("--multiday", action="store_true", help="Separate R3 cross-session replay")
    parser.add_argument("--suite", help="Limit to one suite ID")
    args = parser.parse_args()
    from lingshu.adapter import Adapter
    from revised_bank.build import artifacts
    from revised_bank.verify import verify_files
    verify_files()
    bank = json.loads(artifacts()["controls.json" if args.controls else "suites.json"])
    if args.multiday:
        bank = {"suites": [multiday(s) for s in bank["suites"]]}
    validate_bank(bank)
    suites = [s for s in bank["suites"] if args.suite is None or args.suite == s["suite_id"]]
    if not suites:
        parser.error("Unknown suite")
    args.output.mkdir(parents=True, exist_ok=False)
    for arm, interval in (("paced", 8.5), ("burst", 0)):
        if args.arm not in (arm, "both"):
            continue
        for suite in suites:
            path = args.output / f"{arm}-{suite['suite_id']}.jsonl"
            with path.open("x", encoding="utf8") as out, Adapter(args.home) as adapter:
                def record(event):
                    print(json.dumps(event, ensure_ascii=False, allow_nan=False), file=out, flush=True)
                replay(suite, adapter, interval, record)
            print(path, flush=True)


if __name__ == "__main__":
    main()
