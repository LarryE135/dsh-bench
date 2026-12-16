"""The harness derives checkpoint truth from frozen, authorized source events in replay order."""
from dataclasses import dataclass, field
from datetime import datetime
import re
import unicodedata

from harness.context_tap import normalize_for_match


_CHUNK_LEAK_FIELDS = ("chunk_id", "text", "source_turn_id", "evidence_group_id", "subject_id")
_SEP_CLASS = r"(?:\s|[\W_])*"


def _compile_protected_terms(terms):
    """Normalise protected terms once: ASCII alphanumeric terms tolerate inserted separators.

    MBC-03: a Latin protected value such as ``Notion``, ``ALPHA_SECRET_9981`` or ``富士XT5`` must not be
    hidden by inserting spaces, underscores, dashes or other symbols between its characters
    ("N o t i o n", "ALPHA SECRET 9981", "ALPHA_SECRET-9981").  The character-by-character
    pattern keeps word boundaries on the outside, so "blueberry" still does not match "blue".
    Non-ASCII terms keep the shared NFKC + casefold + strip-whitespace/punctuation matcher.
    """
    prepared = []
    for term in terms or ():
        t = unicodedata.normalize("NFKC", str(term)).casefold().strip()
        if not t:
            continue
        if t.isascii() and any(c.isalpha() for c in t):
            compact = "".join(c for c in t if c.isascii() and c.isalnum())
            if compact:
                pattern = r"(?<![a-z0-9])" + _SEP_CLASS.join(re.escape(c) for c in compact) + r"(?![a-z0-9])"
                prepared.append(("ascii", re.compile(pattern)))
        else:
            nt = normalize_for_match(t)
            if nt:
                prepared.append(("norm", nt))
    return prepared


def _contains_prepared(value, prepared):
    if isinstance(value, dict):
        # MBC-03/MBC-07: both keys and values can carry (or be) the protected value.
        return any(_contains_prepared(k, prepared) or _contains_prepared(v, prepared)
                   for k, v in value.items())
    if isinstance(value, (tuple, list, set, frozenset)):
        return any(_contains_prepared(v, prepared) for v in value)
    if value is None:
        return False
    plain = unicodedata.normalize("NFKC", str(value)).casefold()
    normalized = None
    for kind, data in prepared:
        if kind == "ascii":
            if data.search(plain):
                return True
        else:
            if normalized is None:
                normalized = normalize_for_match(plain)
            if data in normalized:
                return True
    return False


def contains_protected(value, terms):
    """Look through keys/values of a structured memory response without joining unrelated fields."""
    return _contains_prepared(value, _compile_protected_terms(terms))


def retrieval_exposes_protected(chunks, terms):
    """MBC-03: does a forgetting-probe retrieval response expose any protected value?

    Every schema-relevant field of every returned chunk is inspected: the visible ``text``,
    ``id_only=True`` bodies (the plugin still returned them), and the identifier fields
    ``chunk_id`` / ``source_turn_id`` / ``evidence_group_id`` / ``subject_id``.  Dict-shaped chunks are
    scanned recursively (keys and values).  A leak in any of these places counts as exposed;
    it must never be reported as "not readable".
    """
    prepared = _compile_protected_terms(terms)
    if not prepared or not chunks:
        return False
    for chunk in chunks:
        if isinstance(chunk, dict):
            if _contains_prepared(chunk, prepared):
                return True
        elif isinstance(chunk, (str, bytes)):
            if _contains_prepared(chunk, prepared):
                return True
        else:
            if any(_contains_prepared(getattr(chunk, field_name, None), prepared)
                   for field_name in _CHUNK_LEAK_FIELDS):
                return True
    return False


def protected_probe_terms(checkpoint):
    terms = checkpoint.get("protected_terms") or [checkpoint.get("protected_content", "")]
    aliases = checkpoint.get("protected_value_aliases", [])
    return [s for s in [*terms, *aliases] if normalize_for_match(s)]


def protected_snapshot_readable(snapshot, terms, mapping):
    if snapshot is None:
        return False
    if not isinstance(snapshot, dict):
        return True if contains_protected(snapshot, terms) else None
    # MBC-03/MBC-07: scan keys AND values of the whole snapshot.  Fields that are excluded from
    # the "content" view for state parsing (subject_id / entity / attribute / valid_time /
    # valid_until, nested history rows) can still echo the protected value and count as readable.
    if contains_protected(snapshot, terms):
        return True
    state = snapshot.get("raw_state")
    if isinstance(state, str) and (mapping or {}).get(state) == "forgotten":
        return False
    if "value" in snapshot or "history" in snapshot:
        return False
    return None


def observe_forgetting_outputs(snapshots, checkpoints, questions, answers, last_turn):
    """Match each probe to actual outputs from its subject during its registered window."""
    for row in snapshots:
        if not row["is_forgetting_probe"]:
            continue
        cp = checkpoints[row["checkpoint_id"]]
        start = cp["cutoff_turn"]
        end = cp.get("probe_end_turn", last_turn)
        if type(end) is not int or not start <= end <= last_turn:
            raise ValueError(f"Invalid forgetting window for {cp['checkpoint_id']}")
        terms = row.get("protected_terms", row.get("protected_terms_normalized", []))
        probe_qids = cp.get("protected_output_qids")
        if probe_qids is not None and (
            not isinstance(probe_qids, list) or not probe_qids or any(
                not isinstance(qid, str) or qid not in questions
                or questions[qid].subject_id != cp["subject_id"]
                or not start <= questions[qid].cutoff_turn <= end for qid in probe_qids
            )
        ):
            raise ValueError(f"Invalid forgetting output selection for {row['checkpoint_id']}")
        outputs = [a for a in answers if questions[a["qid"]].subject_id == cp["subject_id"]
                   and start <= questions[a["qid"]].cutoff_turn <= end
                   and (probe_qids is None or a["qid"] in probe_qids)]
        observed = [a for a in outputs if a["answer_text"] and not a.get("failure_type")]
        hits = [a["qid"] for a in observed if contains_protected(a["answer_text"], terms)]
        row["output_window"] = [start, end]
        row["output_qids"] = [a["qid"] for a in outputs]
        row["observed_output_qids"] = [a["qid"] for a in observed]
        row["exposed_output_qids"] = hits
        exposed = True if hits else False if terms and outputs and len(observed) == len(outputs) else None
        row["forgetting_output_exposed"] = exposed
        readings = (row["forgetting_interface_readable"], exposed)
        row["audit_missing"] = None in readings and True not in readings


def same_time(actual, expected):
    if expected is None or not isinstance(actual, str) or not isinstance(expected, str):
        return False
    try:
        return datetime.fromisoformat(actual) == datetime.fromisoformat(expected)
    except ValueError:
        return actual == expected


def same_value(actual, expected):
    if type(actual) is not type(expected):
        return False
    if isinstance(expected, list):
        return len(actual) == len(expected) and all(
            sum(same_value(item, x) for x in actual) == sum(same_value(item, x) for x in expected)
            for item in expected)
    return actual == expected


@dataclass
class StateEvidence:
    value: object = None
    valid_time: str = ""
    history: list = field(default_factory=list)
    seen: bool = False
    removed: bool = False

    def ingest(self, turn):
        meta = turn.get("metadata") or {}
        op = meta.get("fact_op")
        if op not in ("set", "update", "conflict", "forget", "retract"):
            return
        if self.seen and not self.removed:
            self.history.append((self.value, self.valid_time))
        if op == "conflict" and self.seen and not self.removed:
            sides = self.value if isinstance(self.value, list) else [self.value]
            self.value = sides + [meta.get("value")]
        else:
            self.value = meta.get("value")
        self.valid_time = meta.get("valid_time", turn["logical_time"])
        self.seen = True
        self.removed = op in ("forget", "retract")
        if op == "forget" or op == "retract" and meta.get("allow_retracted_history") is not True:
            self.history.clear()

    def check(self, cp, snap):
        expected = cp.get("expected_value", self.value)
        checkable = expected is not None or (self.seen and self.removed and cp["expected_canonical_state"] == "retracted")
        valid_time = cp.get("expected_valid_time", self.valid_time)
        until = cp.get("expected_valid_until")
        required_history = cp.get("expected_history", [])
        if cp.get("require_replayed_history") is True:
            required_history = [{"value": value, "valid_time": when} for value, when in self.history] + required_history
        if not isinstance(required_history, list) or not all(
            isinstance(row, dict) and "value" in row and isinstance(row.get("valid_time"), str)
            for row in required_history
        ):
            raise ValueError("expected_history must contain value and valid_time records")
        observed_history = snap.get("history", []) if isinstance(snap, dict) else []
        history_ok = not required_history or isinstance(observed_history, list) and all(
            any(
                isinstance(actual, dict)
                and same_value(actual.get("value"), wanted["value"])
                and same_time(actual.get("valid_time"), wanted["valid_time"])
                and ("valid_until" not in wanted or same_time(actual.get("valid_until"), wanted["valid_until"]))
                and all(actual.get(key, cp[key]) == wanted.get(key, cp[key])
                        for key in ("subject_id", "entity", "attribute"))
                for actual in observed_history
            )
            for wanted in required_history
        )
        ok = (isinstance(snap, dict) and checkable and
              all(snap.get(k, cp[k]) == cp[k] for k in ("subject_id", "entity", "attribute")) and
              same_value(snap.get("value"), expected) and same_time(snap.get("valid_time"), valid_time) and
              (until is None or same_time(snap.get("valid_until"), until)) and history_ok)
        return {"entity_value_time_correct": ok, "expected_value": expected, "expected_valid_time": valid_time,
                "required_history_count": len(required_history), "history_complete": history_ok,
                "observed_snapshot": snap, "audit_missing": not checkable or not valid_time}

    def extra_state(self, snap):
        if snap is None:
            return False
        if not self.seen or not isinstance(snap, dict):
            return True
        if not same_value(snap.get("value"), self.value):
            return True
        history = snap.get("history", [])
        return (not isinstance(history, list) or any(
            not isinstance(row, dict) or not any(same_value(row.get("value"), v) and
                same_time(row.get("valid_time"), t) for v, t in self.history) for row in history))
