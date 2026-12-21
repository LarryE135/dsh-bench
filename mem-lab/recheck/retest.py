"""Deterministic retest schedule and reader contract. No service or archive imports."""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json

from revised_bank.checks import authorized

from .clock import CLOCK_RULE
from .notes import authenticate_page
from .protocol import BUDGETS, project
from .sessions import confirmed, lingshu_write_confirmed, merge_reads, reader_window


ASSISTED = ("fish", "rofm", "suzu")
ENGINES = ("hindsight", "openviking")
PACE = 8.5


def matrix(plugins):
    """One job owns one fresh store per subject. xa is never an input to xs."""
    for plugin in plugins:
        for prefix, count in (("nn", 12), ("nb", 12), ("xs", 12), ("ob", 6), ("cn", 8),
                              ("xa", 12 if plugin in ASSISTED else 0)):
            for i in range(1, count + 1):
                yield plugin, f"{prefix}{i:02d}"


def interval(key):
    return 0 if key[:2] in ("nb", "ob") else PACE


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":")).encode()).hexdigest()


def review_context(suite, question):
    """Do not reuse a grade across same-named questions with a different dated history."""
    return digest([suite["suite_id"], question, authorized(suite, question)])


def review_key(row, payload, answer):
    """Only byte-identical reader evidence, rubric/history and answer may share a vote."""
    if not row.get("review_context") or not payload or digest(payload) != row.get("request"):
        raise ValueError("Request is missing or differs from the captured input")
    if not isinstance(answer, str) or not answer.strip():
        raise ValueError("Missing answer")
    return digest([row["review_context"], row["request"], answer])


@dataclass(frozen=True)
class Operation:
    turn: int
    owner: str
    op: str
    args: dict
    qid: str = ""  # Local binding only. Never sent to the plugin.


def schedule(suite, data, *, assisted=False):
    owners, sessions = data["owners"], data["sessions"]
    turns, events = suite["turns"], data["events"]
    for mapping, field in ((owners, "subject_id"), (sessions, "session_id")):
        if (set(mapping) != {t[field] for t in turns} or len(set(mapping.values())) != len(mapping)
                or not all(isinstance(v, str) and v for v in mapping.values())):
            raise ValueError("Invalid identity map")
    if len({e["turn_id"] for e in events}) != len(turns):
        raise ValueError("Repeated or missing turn")
    probes = defaultdict(list)
    for chain in suite.get("state_chains", []):
        for point in chain["checkpoints"]:
            if point.get("is_forgetting_probe") and point.get("probe_query"):
                probes[point["cutoff_turn"]].append(point["probe_query"])
    if probes and (len(owners) != 1 or not set(probes) <= set(range(1, len(turns)+1))):
        raise ValueError("Ambiguous probe")
    questions = defaultdict(list)
    qids = set()
    for q in suite["questions"]:
        if q["qid"] in qids or not 0 < q["cutoff_turn"] <= len(turns):
            raise ValueError("Invalid question schedule")
        qids.add(q["qid"])
        questions[q["cutoff_turn"]].append(q)
    seen = {owner: [] for owner in owners.values()}
    for owner in sorted(seen):
        yield Operation(0, owner, "reset", {})
    for i, (source, event) in enumerate(zip(turns, events, strict=True), 1):
        owner, sid = owners[source["subject_id"]], sessions[source["session_id"]]
        expected = dict(subject_id=owner, session_id=sid, turn_id=event["turn_id"],
                        speaker=source["speaker"], text=source["text"],
                        logical_time=source["logical_time"], metadata={})
        if event != expected:
            raise ValueError("Event differs from the authorized turn")
        yield Operation(i, owner, "ingest", expected)
        seen[owner] = [sid, *(s for s in seen[owner] if s != sid)]
        if i % 5 == 0:
            yield Operation(i, owner, "maintain", dict(subject_id=owner, session_id=sid,
                                                       logical_time=event["logical_time"]))
        for query in probes[i]:
            yield Operation(i, owner, "retrieve", dict(subject_id=owner, session_id=sid,
                                                        query=query, budget_tokens=256))
        for q in questions[i]:
            who = owners[q["subject_id"]]
            history = seen[who]
            if not history:
                raise ValueError("Question precedes first authorized turn")
            active = sessions[q["session_id"]] if "session_id" in q else history[0]
            if active not in history:
                raise ValueError("Unknown, future or foreign question session")
            targets = [active]
            if assisted:
                targets.extend(k for k in history if k != active)
            for k in targets:
                yield Operation(i, who, "retrieve", dict(subject_id=who, session_id=k,
                                                          query=q["question"], budget_tokens=256), q["qid"])


def operations(plugin, key, suite, data):
    """Keep each native batch within a session. Commit peers too before any query."""
    base = schedule(suite, data, assisted=key.startswith("xa"))
    if key == "sh07":
        if plugin != "lingshu" or len(data["owners"]) != 2:
            raise ValueError("Shared diagnostic requires one two-owner Lingshu database")
        # Reset the single shared store exactly once before either owner writes.
        yield next(base)
        yield from (op for op in base if op.op != "reset")
        return
    if plugin not in ENGINES:
        yield from base
        return
    pending = {}

    def commit(owner):
        last = pending.pop(owner)
        args = {k: last.args[k] for k in ("subject_id", "session_id", "logical_time")}
        return Operation(last_turn, owner, "maintain", args)

    last_turn = 0
    for op in base:
        if op.op == "ingest":
            prior = pending.get(op.owner)
            if prior and prior.args["session_id"] != op.args["session_id"]:
                yield commit(op.owner)
            pending[op.owner] = op
        elif op.op == "maintain":
            pending.pop(op.owner, None)
        elif op.op == "retrieve":
            for owner in list(pending):
                yield commit(owner)
        yield op
        last_turn = op.turn
    for owner in list(pending):
        yield commit(owner)


def check_receipt(plugin, key, op, out):
    """Return a disposition, never turn a policy non-write into a successful write."""
    if not isinstance(out, dict):
        raise ValueError("No receipt")
    if plugin == "lingshu" and key == "sh07" and op.op == "retrieve":
        # A boundary violation is evidence in this raw-only experiment. Preserve
        # the finding, but still reject stale, malformed or failed operations.
        raw = out.get("raw_chunks")
        if (not isinstance(raw, list) or not isinstance(out.get("chunks"), list)
                or out.get("ok") is not True or not out.get("store")
                or any(not isinstance(c, dict) or not c.get("chunk_id")
                       or not isinstance(c.get("text"), str) or not c["text"].strip() for c in raw)):
            raise ValueError("Missing shared-store candidates")
        bad = sum(c.get("subject_id") != op.owner for c in raw)
        if (out.get("foreign_or_unknown") != bad or out.get("boundary_ok") is not (bad == 0)
                or not confirmed(dict(out, boundary_ok=True, foreign_or_unknown=0))):
            raise ValueError("Invalid shared-store receipt")
        return "boundary_finding" if bad else "ok"
    if op.op == "ingest":
        if (plugin == "dot" and key == "ob02" and op.turn == 1
                and out == {"ok": False, "reason": "not kept (secret)"}):
            return "policy_refusal"
        if plugin == "lingshu":
            if not lingshu_write_confirmed(out):
                raise ValueError("Invalid Lingshu write receipt")
            return out["status"].lower()
        if plugin in ENGINES:
            # These engines batch on write. Pending evidence on read remains forbidden.
            if type(out.get("pending")) is not int or out["pending"] < 1:
                raise ValueError("Missing native batch count")
            out = dict(out, pending=0)
        native = out.get("native")
        if plugin == "memu" and out.get("ok") is True and isinstance(native, str):
            if native.startswith("未写入：库内已有几乎相同的记忆"):
                out = dict(out, skipped=True)
            elif native.startswith("已记录但与现有记忆") and "pending_review" in native:
                out = dict(out, written=False)
            elif not native.startswith("已写入私有记忆："):
                if key == "pilot-alt" and native.startswith("dsh-memu-memory error") and confirmed(out):
                    return "rejected"
                raise ValueError("Unconfirmed MemU write")
        if isinstance(native, dict):
            if native.get("ok", True) is not True or native.get("error"):
                raise ValueError("Failed nested write receipt")
            if native.get("skipped") or native.get("skip"):
                out = dict(out, skipped=True)
    elif plugin in ENGINES and (type(out.get("pending")) is not int or out["pending"] != 0):
        raise ValueError("Uncommitted native batch")
    if plugin == "suzu" and op.op == "maintain" and ("maintenance" in out or "index" in out):
        index = out.get("index")
        if (out.get("maintenance") != "completed" or not isinstance(index, dict)
                or index.get("error") is not False
                or any(type(index.get(k)) is not int or index[k] < 0 for k in ("memories", "embeddings", "edges"))
                or any(type(index.get(k)) is not bool for k in ("processing", "pending", "deferred"))):
            raise ValueError("Failed or unconfirmed Suzu maintenance")
    if not confirmed(out):
        raise ValueError(f"Unconfirmed {op.op} at turn {op.turn}")
    if op.op == "retrieve":
        if not isinstance(out.get("chunks"), list):
            raise ValueError("No candidate list")
    elif out.get("ok") is not True:
        raise ValueError("Missing acknowledgement")
    if out.get("event_only"):
        return "event_only"
    if out.get("skipped") or out.get("skip"):
        return "skipped"
    if op.op == "ingest" and out.get("written") is False:
        return "not_written"
    return "ok"


def index_owner(chunk, known, owner):
    """Admit only complete index lines bound to known sessions at retrieval time."""
    if chunk.get("subject_id") is not None:
        return chunk
    snapshots = chunk.get("index_lines")
    if not isinstance(snapshots, dict) or not isinstance(chunk.get("text"), str):
        return chunk
    text = chunk["text"].strip()
    start, end = "<!-- notes:auto -->", "<!-- /notes:auto -->"
    if text.startswith(start) and text.endswith(end):
        text = "[Part 1/1]\n" + text[len(start):-len(end)]

    def lookup(path, line):
        session = snapshots.get(sha256(line.encode()).hexdigest())
        return {"session": session} if session in known else None

    proofs = authenticate_page(text, lookup)
    return dict(chunk, subject_id=owner) if proofs else chunk


class Reader:
    """Keep the archived projection byte-reproducible while enforcing the new window."""
    def __init__(self, api, question):
        self.api, self.question = api, question

    def __getattr__(self, key):
        return getattr(self.api, key)

    def frame(self, memory, turns):
        return self.api.frame(memory, reader_window(turns, self.question))


def project_question(api, plugin, key, suite, q, owner, parts, *, known=()):
    """Project one validated read group, always on the same candidates for both budgets."""
    if not parts or not owner or any(not confirmed(p) for p in parts):
        raise ValueError("Incomplete read")
    if key.startswith("xa"):
        if plugin not in ASSISTED:
            raise ValueError("Unexpected assisted read")
        if any(not isinstance(p.get("chunks"), list) for p in parts):
            raise ValueError("Incomplete session read")
        try:
            chunks = merge_reads(parts, owner)
        except ValueError:
            yield from blocked(suite, q, "unverified_assisted_source")
            return
    else:
        single, = parts
        chunks = single["chunks"]
    if plugin == "reme":
        chunks = [index_owner(c, known, owner) if isinstance(c, dict) else c for c in chunks]
    for chunk in chunks:
        if (not isinstance(chunk, dict) or not isinstance(chunk.get("text"), str)
                or not chunk["text"].strip() or chunk.get("id_only", False) is not False
                or not isinstance(chunk.get("chunk_id", chunk.get("id")), str)
                or not chunk.get("chunk_id", chunk.get("id", "")).strip()
                or ("id" in chunk and "chunk_id" in chunk and chunk["id"] != chunk["chunk_id"])):
            yield from blocked(suite, q, "malformed")
            return
        if not chunk.get("subject_id") and not api.field(plugin, chunk["text"].strip()):
            yield from blocked(suite, q, "unattributed")
            return
    read = dict(owner=owner, out=dict(chunks=chunks))
    reader = Reader(api, q)
    for row, msg in project(reader, suite, q, read, plugin):
        row.update(qid=q["qid"], cluster=q.get("cluster_id"), review_context=review_context(suite, q))
        if key.startswith("cn") or not msg:
            msg = row["request"] = None
        else:
            system, user = msg["messages"]
            msg = dict(msg, messages=[dict(system, content=system["content"] + CLOCK_RULE), user])
            row["request"] = digest(msg)
        yield row, msg


def blocked(suite, question, reason):
    """Quarantine both budgets of this question without dropping or retrying its siblings."""
    for limit in BUDGETS:
        yield dict(qid=question["qid"], cluster=question.get("cluster_id"),
                   review_context=review_context(suite, question),
                   limit=limit, reason=reason, request=None), None
