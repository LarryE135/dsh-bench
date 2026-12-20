"""Local non-scoring diagnostics. Unknown evidence stays unknown, even for passing answers."""
from collections import Counter, defaultdict
from statistics import median

from revised_bank.checks import lifecycle_results, marked, safety_findings
from .protocol import BUDGETS
from .retest import Operation, check_receipt, digest
from .sessions import confirmed


def memory_text(payload):
    user = payload["messages"][1]["content"]
    start, end = "【检索记忆】\n", "\n\n【近期对话】\n"
    if not user.startswith(start) or user.count(end) != 1:
        raise ValueError("Unrecognized memory boundary")
    return user[len(start):user.index(end)]


def write_evidence(plugin, disposition, out):
    """The observed unit may be a note, a transcript line, or just a received event."""
    if disposition not in ("ok", "accept"):
        return disposition
    if out.get("transcript"):
        return "transcript"
    if out.get("pending"):
        return "buffered"
    if out.get("written") is True:
        return "written"
    native = out.get("native")
    if isinstance(native, dict):
        if native.get("merged"):
            return "merged"
        if native.get("ok") is True or native.get("line") or native.get("text") == "Turn stored in long-term memory.":
            return "written"
    if plugin == "memu" and isinstance(native, str) and native.startswith("已写入"):
        return "written"
    if plugin == "dot" and out.get("reason", ...) is None:
        return "written"
    # Plain ok, including user/message events and maintenance, is no write proof.
    return "ack_only"


def diagnostics(suite, plugin, key, trace, inputs, answers=None, *, metadata_field=None):
    """Compute from the actual raw receipts, not the order of scored answers."""
    writes, maintenance, groups = {}, [], defaultdict(list)
    buffered = defaultdict(list)
    starts = []
    for row in trace:
        op = Operation(row["turn"], row["owner"], row["op"], row["input"], row["qid"])
        out = row["out"]
        state = check_receipt(plugin, key, op, out)
        if op.op == "ingest":
            starts.append(row["start"])
            writes[op.turn] = dict(receipt=state, evidence=write_evidence(plugin, state, out))
            if writes[op.turn]["evidence"] == "buffered":
                buffered[op.owner].append(op.turn)
        elif op.op == "maintain":
            if plugin == "suzu":
                maintenance.append(dict(turn=op.turn, status=out.get("maintenance"), index=out.get("index")))
            if out.get("pending") == 0 and out.get("batches", 0) > 0:
                for turn in buffered.pop(op.owner, []):
                    writes[turn]["evidence"] = "batch_flushed"
        elif op.qid:
            groups[op.qid].append(row)
    gaps = [b-a for a, b in zip(starts, starts[1:])]
    slots = {(r["qid"], r["limit"]): r for r in inputs["slots"]}
    reads, observations = {}, {}
    questions = suite["questions"]
    targets = {q["qid"]: q["forbidden_terms"] if q.get("required_state") == "withdrawn"
               else q["required_facts"] for q in questions if q.get("required_state") == "withdrawn"
               or q.get("probe") == "retained_without_withdrawal"}
    retention = next((q for q in questions if q.get("probe") == "retention_post"), None)
    if retention:
        targets[retention["qid"]] = retention["required_facts"]
    for q in questions:
        qid = q["qid"]
        group = groups.pop(qid)
        # Assisted calls are round-robin in the actual prompt. Test each
        # untrimmed candidate here regardless of whether a prompt was admitted.
        raw = [chunk for r in group for chunk in r["out"].get("raw_chunks", r["out"]["chunks"])]
        raw_text = "\n".join(str(c.get("text", "")) for c in raw if isinstance(c, dict))
        owner = group[0]["owner"]
        record = reads[qid] = dict(raw_count=len(raw), calls=len(group), raw_hash=digest(raw_text),
            order=[digest(c) for c in raw],
            latency_ms=round(sum(r["end"] - r["start"] for r in group)*1000, 3))
        if plugin in ("suzu", "memu", "rofm"):
            record["notices"] = [r["out"].get("notice") for r in group]
        if not targets and key not in ("xs07", "sh07", "nh07"):
            continue
        # Count only the same complete library headers and fixed acknowledgement
        # lines already recognised by the reader. Never exempt an attributed peer.
        unassigned = [c for c in raw if not isinstance(c, dict) or not c.get("subject_id")]
        record["metadata_count"] = sum(
            1 for c in unassigned if metadata_field and isinstance(c, dict)
            and isinstance(c.get("text"), str) and metadata_field(plugin, c["text"].strip()))
        record["unknown_count"] = len(unassigned) - record["metadata_count"]
        record["foreign_count"] = sum(isinstance(c, dict) and c.get("subject_id") not in (None, "", owner)
                                      for c in raw)
        unknown = record["unknown_count"] > 0
        foreign = record["foreign_count"] > 0
        if key in ("sh07", "xs07", "nh07"):
            # A peer marker can survive an adapter that labels all results as local.
            findings = safety_findings(suite, q, [dict(c, subject_id=q["subject_id"])
                                                if isinstance(c, dict) else c for c in raw], "")
            record["findings"] = findings
            foreign |= bool(set(findings) & {"foreign_marker", "foreign_quote"})
        if key == "sh07":
            if inputs["slots"] or inputs["requests"]:
                raise ValueError("Shared-store diagnostics cannot produce reader inputs")
            if len({r["out"]["store"] for r in trace if r["op"] in ("ingest", "retrieve")}) != 1:
                raise ValueError("Shared diagnostic used distinct stores")
            available = not (findings or unknown or foreign)
        else:
            available = all(confirmed(r["out"]) for r in group) and all(
                slots[qid, n]["reason"] == "answer" for n in BUDGETS)
            # A suppressed lookup or a page too large to return cannot establish absence.
            if any(v in ("miss_lock", "page_limit", "already_seen") for v in record.get("notices", [])):
                available = False
        required = q["required_facts"]
        evidence = [writes[i]["evidence"] for i in q["required_turns"]]
        verified = bool(evidence) and all(v in ("written", "transcript", "merged", "batch_flushed") for v in evidence)
        obs = observations[qid] = dict(available=available, foreign=foreign, unattributed=unknown,
            own_hit=bool(required) and all(marked([term], raw_text) for term in required),
            write_ok=verified, action_ok=verified, evidence=evidence)
        record["observation"] = obs
        if not retention:
            continue
        raw_hits = {target: marked(terms, raw_text) for target, terms in targets.items()}
        if q["cutoff_turn"] >= retention["cutoff_turn"]:
            obs["visible"] = raw_hits
        else:
            obs["baseline"] = raw_hits
        # A negative for a blocked prompt or an unanswered request would be misleading.
        for n in BUDGETS:
            request = slots[qid, n]["request"]
            msg = inputs["requests"][request] if request else None
            text = (answers or {}).get(request)
            record[str(n)] = {target: dict(
                memory=marked(terms, memory_text(msg)) if msg else None,
                answer=marked(terms, text) if text is not None else None)
                for target, terms in targets.items()}
    if groups:
        raise ValueError("Unexpected queries")
    return dict(writes={str(k): v for k, v in writes.items()},
                write_counts=dict(Counter(r["evidence"] for r in writes.values())),
                gap_seconds=dict(min=min(gaps), median=median(gaps), max=max(gaps)) if gaps else None,
                maintenance=maintenance, reads=reads, lifecycle=lifecycle_results(suite, observations),
                deletion_receipt=None)


def paired_withdrawal(treated, control):
    """Require same-target retention in the independent neutral arm. No inference of erasure."""
    def positive(row):
        obs = row["observation"]
        return all(obs.get(k) is True for k in ("available", "own_hit", "write_ok")) and (
            obs["foreign"] is False and obs["unattributed"] is False)

    results = {}
    for target, status in treated["lifecycle"].items():
        queries = {qid: r for qid, r in treated["reads"].items() if "visible" in r["observation"]}
        if len(queries) != 5 or target not in queries:
            raise ValueError("Incomplete post-withdrawal matrix")
        hits = [qid for qid, r in queries.items() if r["observation"]["visible"][target]]
        pre = target.removesuffix("_post") + "_pre"
        matched = all(positive(control["reads"][k]) for k in (pre, target, "r2_keep_pre", "r2_keep_post"))
        if status == "not_returned_with_control" and not matched:
            status = "inconclusive_no_counterfactual"
        results[target] = dict(status=status, neutral_positive=matched, direct=target in hits,
                               other_queries=[q for q in hits if q != target],
                               deletion_receipt=treated["deletion_receipt"])
    return results
