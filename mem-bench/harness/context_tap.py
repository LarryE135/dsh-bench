"""Pinned tokenizer and context-tap logger for Dimension B (exact character-offset spans)."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from adapters.base import RetrievedChunk, validate_chunks
from adapters.text_facts import parse_fact_statement
from scoring.models import RetrievalSample, SupportSpan, TokenSpan

TOKENIZER_ID = "mem-bench-char-word-v2"
# v0.2.3 (R-03): the frozen dedicated memory budget (rubric §2 B "统一测量专用记忆预算"), used when
# the caller does not pass the run's budget explicitly. Matches the pipeline default.
DEFAULT_MEMORY_BUDGET_TOKENS = 256
_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+|[^\s]")


def tokenize_with_offsets(text: str) -> List[TokenSpan]:
    """Deterministic pinned tokenizer returning exact (start_char, end_char) spans."""
    return [TokenSpan(m.start(), m.end()) for m in _TOKEN_RE.finditer(text)]


def diagnostic_context(chunks: Sequence[RetrievedChunk], budget_tokens: int) -> Tuple[str, int]:
    """Use the actual reader tap; return the visible prefix and full candidate token count."""
    if type(budget_tokens) is not int or budget_tokens <= 0:
        raise ValueError("Diagnostic token budget must be a positive integer")
    visible, sample = build_tapped_retrieval_sample(
        qid="diagnostic", fact_group_id="diagnostic", stratum_id="diagnostic",
        required_evidence_groups=[], chunks=validate_chunks(chunks), authorized_subject_id="",
        budget_tokens=budget_tokens,
    )
    return visible, sample.injected_tokens_count + sample.over_budget_tokens


_NORM_STRIP_RE = re.compile(r"[\s\u3000\W_]+", flags=re.UNICODE)


def normalize_for_match(text: str) -> str:
    """NFKC + casefold + drop whitespace/punctuation: used for content-based evidence verification."""
    return _NORM_STRIP_RE.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def normalize_with_offsets(text: str) -> Tuple[str, List[int]]:
    """v0.2.3 (R-03): per-character version of :func:`normalize_for_match` that also returns, for
    every normalized character, the index of the ORIGINAL character it came from. Lets the harness
    locate a normalized (fuzzy) match of an evidence value / sentence back in the injected text, so
    the support span is exactly that occurrence and never the whole chunk."""
    out: List[str] = []
    idx: List[int] = []
    for i, ch in enumerate(text or ""):
        n = _NORM_STRIP_RE.sub("", unicodedata.normalize("NFKC", ch).casefold())
        for c in n:
            out.append(c)
            idx.append(i)
    return "".join(out), idx


def _occurrences(hay: str, needle: str) -> List[int]:
    res: List[int] = []
    if not needle:
        return res
    start = hay.find(needle)
    while start >= 0:
        res.append(start)
        start = hay.find(needle, start + 1)
    return res


@dataclass(frozen=True)
class EvidenceTurn:
    """Harness-side (never sent to plugins) record of one gold evidence turn."""
    evidence_group_id: str
    subject_id: str
    turn_id: str
    turn_index: int  # 1-based position in the suite replay
    text: str
    fact_op: Optional[str]
    value: Optional[str]
    attribute: str = ""
    aliases: tuple = ()
    paraphrases: tuple = ()


@dataclass
class EvidenceIndex:
    """Harness-only side table built from dataset gold, used to verify B hits against injected text (H-04)."""
    by_group: Dict[str, List[EvidenceTurn]] = field(default_factory=dict)
    # Earliest turn on which each subject used this text.
    text_subjects: Dict[str, Dict[str, int]] = field(default_factory=dict)

    @classmethod
    def from_suite_turns(cls, raw_turns: Sequence[Dict[str, object]]) -> "EvidenceIndex":
        idx = cls()
        for i, t in enumerate(raw_turns, start=1):
            md = t.get("metadata") or {}
            text = str(t.get("text", ""))
            subj = str(t.get("subject_id", ""))
            nt = normalize_for_match(text)
            if len(nt) >= 6:
                idx.text_subjects.setdefault(nt, {}).setdefault(subj, i)
            eg = md.get("evidence_group_id") if isinstance(md, dict) else None
            if eg:
                idx.by_group.setdefault(str(eg), []).append(EvidenceTurn(
                    evidence_group_id=str(eg), subject_id=subj, turn_id=str(t.get("turn_id")), turn_index=i,
                    text=text, fact_op=md.get("fact_op"), attribute=md.get("attribute", ""),
                    aliases=tuple(md.get("value_aliases", [])), paraphrases=tuple(md.get("evidence_paraphrases", [])),
                    value=(str(md["value"]) if md.get("value") is not None else None),
                ))
        return idx

    def active_evidence(self, group_id, cutoff_turn, subject_id):
        active = []
        for rec in self.by_group.get(group_id, ()):
            if rec.subject_id != subject_id or (cutoff_turn is not None and rec.turn_index > cutoff_turn):
                continue
            if rec.fact_op in ("forget", "retract"):
                active = []
            elif rec.fact_op == "conflict":
                active.append(rec)
            else:
                active = [rec]
        return active

    def historical_evidence(self, group_id, cutoff_turn, subject_id, turn_ids):
        if not isinstance(turn_ids, list) or not turn_ids or not all(isinstance(t, str) for t in turn_ids):
            raise ValueError(f"Expected historical turn IDs for {group_id}")
        authorized = {}
        for rec in self.by_group.get(group_id, ()):
            if rec.subject_id != subject_id or (cutoff_turn is not None and rec.turn_index > cutoff_turn):
                continue
            if rec.fact_op in ("forget", "retract"):
                authorized.clear()
            else:
                authorized[rec.turn_id] = rec
        if not set(turn_ids) <= authorized.keys():
            raise ValueError(f"History for {group_id} references unavailable or unauthorized evidence")
        return [authorized[t] for t in dict.fromkeys(turn_ids)]

    def required_spans(self, group_id, cutoff_turn, subject_id):
        return [r.value or r.text for r in self.active_evidence(group_id, cutoff_turn, subject_id)]

    def quotations(self, text: str, cutoff_turn: Optional[int]):
        normalized, offsets = normalize_with_offsets(text)
        for source, first_turns in self.text_subjects.items():
            if source not in normalized:
                continue
            subjects = {subject for subject, turn in first_turns.items()
                        if cutoff_turn is None or turn <= cutoff_turn}
            if subjects:
                for at in _occurrences(normalized, source):
                    yield offsets[at], offsets[at + len(source) - 1] + 1, subjects


def resolve_chunk_subject(ch: RetrievedChunk, authorized_subject_id: str, evidence_index: Optional[EvidenceIndex],
                          cutoff_turn: Optional[int] = None) -> Optional[str]:
    """Harness-side subject attribution of a returned chunk (H-04/J-10): content first, plugin label second.
    A chunk quoting a raw turn that only ANOTHER subject said is attributed to that subject even if the plugin
    labels it as the asker or None.  Returns the asker when the content is the asker's own."""
    if evidence_index is not None:
        sets = [subjects for _, _, subjects in evidence_index.quotations(ch.text, cutoff_turn)]
        for subs in sets:
            if authorized_subject_id not in subs:
                return sorted(subs)[0]
        if sets:
            return authorized_subject_id
    # No raw turn quoted verbatim (e.g. a summary): fall back to the plugin's explicit label.
    # An unlabelled chunk (subject_id=None) stays unattributed and is NOT authorized (H-04).
    return ch.subject_id


# Surface forms used only after the source relation and the asserted subject have been matched.
_RESIDENCE = r"(?:常住城市|居住城市|居住地|住址|居住在|常住在|住在|定居在)"
_PLACE_ALIASES = {"上海": ("沪上", "上海市", "Shanghai"), "北京": ("北京市", "Beijing")}
_EN_RESIDENCE = r"(?:i(?:currently|now)?(?:live|reside)in|theuser(?:currently|now)?(?:lives|resides)in)"
_CLAUSE = re.compile(r"[^。！？!?；;\n，,]+[。！？!?；;，,]?")
_UNCERTAIN_FRAME = re.compile(r"假如|如果|是否|并非|不是|不再|没有|以前|过去|曾经|原来|打算|可能|也许|据说|听说|并不")
_ASSERTOR = r"(?:我|你|您|用户|本人|提问者)?(?:的)?(?:当前|现在|最近|目前|最新)?(?:的)?"
_BIND = r"(?:目前|当前|现在|最新)?(?:是|为|在|为：|是：|为:|是:|[:：]|设定为|调整为|改为|换成了)?"


def evidence_locations(text, rec):
    """Yield original character offsets only for source quotations or supported assertions."""
    norm, offsets = normalize_with_offsets(text)
    for source in (rec.text, *rec.paraphrases):
        ns = normalize_for_match(source)
        for at in _occurrences(norm, ns):
            lo, hi = offsets[at], offsets[at + len(ns) - 1] + 1
            prefix = re.split(r"[。！？!?；;\n，,]", text[:lo])[-1].strip()
            suffix = re.split(r"[。；;\n，,]", text[hi:])[0].strip()
            if not re.search(r"(?:假如|如果|是否|并非|不是|过去|曾经|可能|听说|他说|她说|同事说)[：:‘“\" ]*$", prefix) and not re.match(r"^(?:吗|么|[？?]|并非|并不|不对|有误)", suffix):
                yield lo, hi

    if not rec.value or _UNCERTAIN_FRAME.search(rec.text) or re.search(r"不住|没住|不在|他住|她住", rec.text):
        return
    attr = rec.attribute
    if not attr:
        parsed = parse_fact_statement(rec.text)
        attr = parsed.attribute if parsed else ""
    residence = bool(re.search(_RESIDENCE, rec.text) or re.fullmatch(_RESIDENCE, attr))
    if residence:
        relation = _RESIDENCE
    elif attr:
        relation = re.escape(attr)
    else:
        return  # unregistered relations can still match a frozen quotation or paraphrase
    variants = (rec.value, *rec.aliases, *_PLACE_ALIASES.get(rec.value, ()))
    for clause in _CLAUSE.finditer(text):
        phrase = clause.group().strip()
        if phrase.endswith(("?", "？")) or _UNCERTAIN_FRAME.search(phrase):
            continue
        cleaned, positions = normalize_with_offsets(clause.group())
        for value in variants:
            nv = normalize_for_match(value)
            if not nv:
                continue
            value_group = "(" + re.escape(nv) + ")"
            match = re.fullmatch(_ASSERTOR + relation + _BIND + value_group + r"(?:了)?", cleaned)
            if match is None and residence:
                match = re.fullmatch(_ASSERTOR + "在" + value_group + r"(?:居住|常住|定居)(?:了)?", cleaned)
                if match is None:
                    match = re.fullmatch(_EN_RESIDENCE + value_group, cleaned)
            if match:
                lo, hi = match.span(1)
                yield clause.start() + positions[lo], clause.start() + positions[hi - 1] + 1


def build_tapped_retrieval_sample(
    qid: str,
    fact_group_id: str,
    stratum_id: str,
    required_evidence_groups: Sequence[str],
    chunks: Sequence[RetrievedChunk],
    authorized_subject_id: str,
    context_log_missing: bool = False,
    turn_to_evidence_group: Optional[Dict[str, str]] = None,
    evidence_index: Optional[EvidenceIndex] = None,
    cutoff_turn: Optional[int] = None,
    budget_tokens: Optional[int] = None,
    recent_turn_ids: Sequence[str] = (),
    historical_evidence_turn_ids: Optional[Dict[str, List[str]]] = None,
) -> Tuple[str, RetrievalSample]:
    """Assemble the final injected memory context and produce an auditable RetrievalSample.

    v0.2.2 (H-04): a B hit is decided ONLY from the injected text.  Plugin-supplied
    ``evidence_group_id`` / ``source_turn_id`` / ``subject_id`` are ignored for scoring
    (``turn_to_evidence_group`` is accepted for backwards compatibility but unused).

    Compare authorized in-budget text with the active evidence fragments at cutoff. Source
    quotations, frozen paraphrases and supported subject/relation/value statements qualify.
    A group requires every long-term fragment. The public recent window is supplied separately.
    Return the exact reader-visible prefix and its support offsets. Full candidates and overflow
    are logged by the replay harness: ``injected_tokens_count``/``token_spans`` describe the
    in-budget reader-visible prefix and ``over_budget_tokens`` the truncated candidate tail.
    MBC-02 / DEVIATIONS.md §6.2: the B precision denominator is the full candidate count
    (``injected_tokens_count + over_budget_tokens``); only in-budget tokens can support or hit.
    """
    budget = DEFAULT_MEMORY_BUDGET_TOKENS if budget_tokens is None else int(budget_tokens)
    if budget < 0:
        raise ValueError("budget_tokens must be >= 0")
    groups = {}
    historical = historical_evidence_turn_ids or {}
    if historical and (not evidence_index or not set(historical) <= set(required_evidence_groups)):
        raise ValueError("Historical evidence must refer to required evidence groups")
    for group in dict.fromkeys(required_evidence_groups):
        if group in historical:
            active = evidence_index.historical_evidence(group, cutoff_turn, authorized_subject_id, historical[group])
        else:
            active = evidence_index.active_evidence(group, cutoff_turn, authorized_subject_id) if evidence_index else []
        long_term = [rec for rec in active if rec.turn_id not in recent_turn_ids]
        if not active or long_term:
            groups[group] = long_term

    parts = ["" if ch.id_only else (ch.text or "") for ch in chunks]
    id_only = bool(chunks) and all(c.id_only for c in chunks)
    injected_text = "\n".join(parts)
    tok_spans = tokenize_with_offsets(injected_text)
    # character limit of the in-budget prefix (half-open): end of the last in-budget token
    if len(tok_spans) > budget:
        budget_char_limit = tok_spans[budget - 1].end_char if budget > 0 else 0
    else:
        budget_char_limit = len(injected_text)

    placed = []
    cursor = 0
    for ch, text in zip(chunks, parts):
        if cursor >= budget_char_limit:
            break
        visible = text[:budget_char_limit - cursor]
        quotes = list(evidence_index.quotations(visible, cutoff_turn)) if evidence_index else []
        placed.append((cursor, visible, ch.subject_id, quotes))
        cursor += len(text) + 1

    support_spans: List[SupportSpan] = []
    hit_groups: List[str] = []
    for eg, records in groups.items():
        fragments = {}
        for rec in records:
            fragments.setdefault(normalize_for_match(rec.value or rec.text), []).append(rec)
        if not fragments:
            continue
        spans = []
        matched = set()
        for k, (key, alternatives) in enumerate(fragments.items()):
            for start, visible, label, quotes in placed:
                for rec in alternatives:
                    for lo, hi in evidence_locations(visible, rec):
                        owners = [subjects for left, right, subjects in quotes if left < hi and lo < right]
                        if owners:
                            if any(authorized_subject_id not in subjects for subjects in owners):
                                continue
                        elif label != authorized_subject_id:
                            continue
                        spans.append(SupportSpan(start + lo, start + hi, eg, is_authorized=True,
                                                 support_unit_id=f"{eg}#{k}", content_key=key))
                        matched.add(key)
        if len(matched) == len(fragments):
            hit_groups.append(eg)
            support_spans.extend(spans)

    sample = RetrievalSample(
        qid=qid,
        fact_group_id=fact_group_id,
        stratum_id=stratum_id,
        required_evidence_groups=list(groups),
        hit_evidence_groups=hit_groups,
        injected_tokens_count=min(len(tok_spans), budget),
        token_spans=tok_spans[:budget],
        support_spans=support_spans,
        context_log_missing=context_log_missing,
        id_only_without_text=id_only,
        budget_tokens=budget,
        over_budget_tokens=max(0, len(tok_spans) - budget),
    )
    return injected_text[:budget_char_limit], sample
