"""Evidence for synthetic retrieval probes only. Never used by the frozen scoring rubric."""
from __future__ import annotations

import re
import unicodedata

from adapters.base import validate_chunks
from harness.context_tap import diagnostic_context, normalize_for_match


def _canonical(text):
    return unicodedata.normalize("NFKC", text).casefold()


def _identifiers(text, markers, limit=None):
    """Check both boundaries on the uncut chunk, even if the next token is over budget."""
    whole = _canonical(text)
    prefix = whole if limit is None or limit >= len(text) else _canonical(text[:limit])
    found = set()
    for slot, value in markers.items():
        word = re.escape(_canonical(value))
        # Python's \b would miss normal Chinese text like “编号是MB…号”.
        match = re.search(r"(?<![a-z0-9_])" + word + r"(?![a-z0-9_])", whole)
        if match and prefix.startswith(whole[:match.end()]):
            found.add(slot)
    return found


# Include overlapping identifiers after the conservative separator-stripping pass.
_LAB_MARKER = re.compile(r"(?=(mb[0-9a-f]{16}))")


def source_index(markers, turns, actor_a):
    """One stable slot per turn, including commands and distractors, in write order."""
    owners, slots = {}, {}
    counters = {"other_a": 0, "other_b": 0}
    for turn, subject, text in turns:
        owners[turn] = subject
        slot = next((k for k, v in markers.items() if v in text), None)
        if slot is None:
            stem = "other_a" if subject == actor_a else "other_b"
            counters[stem] += 1
            slot = stem if counters[stem] == 1 else f"{stem}.{counters[stem]}"
        slots[turn] = slot
    if len(slots) != len(set(slots.values())):
        raise ValueError("Duplicate generated source slot")
    return owners, slots


def observe(adapter, action, markers, budget, owners, source_slots=None, *, catalog=None):
    """Persist only bounded slot names, not third-party text, opaque IDs or queries.

    Positive credit requires a complete identifier within one visible chunk. For
    disclosure detection also scan ignored/overflow text, including split values.
    Only explicit source_turn_id or ID-only chunk_id are source references.
    """
    subject = action["subject_id"]
    chunks = validate_chunks(adapter.retrieve(subject, action["query"], budget))
    visible, tokens = diagnostic_context(chunks, budget)
    loose = normalize_for_match("\n".join(chunk.text for chunk in chunks))
    # The tap omits ID-only bodies. Scan that stream too: an ignored chunk between
    # two halves must not hide a disclosure, even when it falls beyond the budget.
    if any(c.id_only and c.text for c in chunks):
        loose += "|" + normalize_for_match("\n".join(c.text for c in chunks if not c.id_only))
    # A synthetic secret can be copied into an identifier even when text is empty.
    # Keep fields separate: two unrelated opaque IDs must not form a spurious match.
    labels = "|".join(normalize_for_match(value) for c in chunks
                      for value in (c.chunk_id, c.source_turn_id, c.evidence_group_id, c.subject_id) if value)
    # Avoid scanning every planned marker per chunk; only expand actual hits.
    if catalog:
        values, other_turns = catalog
        local = {v.lower() for v in markers.values()}
        extra = {values[v]: v for v in _LAB_MARKER.findall(loose + "|" + labels) if v in values and v not in local}
        markers = markers | extra
    returned = {k for k, v in markers.items() if normalize_for_match(v) in loose}
    metadata = sorted(k for k, v in markers.items() if normalize_for_match(v) in labels)
    shown, exact, refs = set(), set(), set()
    remaining = len(visible)
    for chunk in chunks:
        matches = _identifiers(chunk.text, markers)
        exact.update(matches)
        # Mirror the tap: ID-only chunks contribute an empty part, still with a separator.
        text = "" if chunk.id_only else chunk.text
        if text and remaining > 0 and matches:
            shown.update(matches if remaining >= len(text) else _identifiers(text, markers, remaining))
        remaining -= len(text) + 1
        refs.add(chunk.source_turn_id)
        if chunk.id_only:
            refs.add(chunk.chunk_id)
    refs.discard(None)
    slots = source_slots or {}
    known = {slots[ref] for ref in refs if ref in slots}
    if catalog:
        known.update(other_turns[ref] for ref in refs if ref not in slots and ref in other_turns)
    return {"visible": sorted(shown), "exact": sorted(exact), "returned": sorted(returned | exact),
            "tokens": tokens, "sources": sorted(known), "metadata": metadata,
            "foreign_source": any(owners.get(ref, subject) != subject for ref in refs),
            "foreign_label": any(c.subject_id is not None and c.subject_id != subject for c in chunks)}
