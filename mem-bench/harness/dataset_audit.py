"""Automated dataset quality, anti-gaming, per-stratum >=20 fact-group, and zero-context leak audit.

Inspired by PersonaMem (--filter_questions zero-context leak check),
LongMemEval haystack window checks, and Rubric v0.2.1 §3.2 per-stratum sample-size gates.
"""

from __future__ import annotations

import difflib
import re
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from harness.dataset_io import check_no_cross_split_fact_group_leakage, paraphrase_qids, read_dataset


@dataclass
class DatasetAuditReport:
    dataset_path: str
    total_turns: int
    total_questions: int
    independent_fact_groups: int
    fact_groups_by_stratum: Dict[str, int]
    strata_below_20_groups: List[str]
    meets_v021_min_20_groups: bool  # True iff EVERY key stratum has >= 20 independent fact groups
    question_type_counts: Dict[str, int]
    missing_question_types: List[str]
    multihop_questions: int
    paraphrase_pairs: int
    zero_context_leak_qids: List[str]
    inside_recent_window_qids: List[str]
    missing_evidence_group_qids: List[str]
    cross_split_leaks: List[str] = field(default_factory=list)
    passed: bool = False
    # ---- v0.2.2 honest labelling (DS-05 template clones / DS-03; v0.2.2 text called the clone item DS-06) --------------------------------
    # NOTE: ``independent_fact_groups`` / ``fact_groups_by_stratum`` / ``meets_v021_min_20_groups``
    # count fact-group IDs only. They do NOT establish statistical independence.
    # Number of structurally distinct groups per stratum: groups whose evidence turns and
    # questions are identical after masking their own attribute/value strings are template
    # clones and count once.
    distinct_group_structures_by_stratum: Dict[str, int] = field(default_factory=dict)
    template_clone_groups_by_stratum: Dict[str, int] = field(default_factory=dict)  # groups that share a structure
    largest_template_clone_cluster: int = 0
    strata_below_min_distinct_structures: List[str] = field(default_factory=list)
    # Independent fact groups per C sub-item per stratum (C_grounded / C_uncertainty / C_boundary)
    c_subitem_groups_by_stratum: Dict[str, Dict[str, int]] = field(default_factory=dict)
    c_subitem_strata_below_min: List[str] = field(default_factory=list)
    subjects_by_stratum: Dict[str, int] = field(default_factory=dict)
    noise_turns: int = 0
    noise_distinct_texts: int = 0
    logical_time_regressions: int = 0
    logical_time_unparseable: int = 0
    # True only when the ID-count gate AND structural distinctness AND per-C-subitem group counts
    # AND monotonic logical time all hold. ``passed`` keeps the legacy structural meaning.
    formal_independence_ready: bool = False
    independence_warnings: List[str] = field(default_factory=list)
    # ---- v0.2.3 (N-9 / N-2) --------------------------------------------------------------
    # Template-family clustering: two groups of a stratum are linked when any of their masked
    # evidence turns / questions (ALL attribute/value strings of the suite masked) is identical
    # or near-identical (difflib ratio >= 0.9); connected components are template families.
    # This catches multi-template variants that defeat exact-signature matching.
    template_families_by_stratum: Dict[str, int] = field(default_factory=dict)
    strata_below_min_template_families: List[str] = field(default_factory=list)
    # Recent-window escape for EVERY question type with required evidence (v0.2.2 checked
    # answerable only); feeds formal_independence_ready, not the legacy ``passed`` gate.
    inside_recent_window_all_types_qids: List[str] = field(default_factory=list)
    # MBC-05: machine-readable tri-state derived from the two gates, stable under
    # dataclasses.asdict / JSON serialisation:
    #   "formal_ready"   -> passed AND formal_independence_ready are both True;
    #   "structure_only" -> legacy structural gate passed, formal independence is NOT established;
    #   "failed"         -> the legacy structural gate did not pass.
    # Only "formal_ready" may be treated as a passed formal dataset-admission check.
    qualification_status: str = "failed"


_REQUIRED_QTYPES = {"answerable", "partial", "false_premise", "expired", "conflict", "boundary"}
_C_SUBITEM_OF = {
    "answerable": "C_grounded",
    "partial": "C_uncertainty", "false_premise": "C_uncertainty", "expired": "C_uncertainty", "conflict": "C_uncertainty",
    "boundary": "C_boundary",
}
_LEGACY_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}):(\d{2})\s*(AM|PM)")


def _parse_logical_time(val: Any) -> Optional[datetime]:
    """ISO-8601 (with offset) or the legacy 'Thu 2026-01-01 9:00 AM CST (UTC+08:00)' form."""
    if not isinstance(val, str) or not val:
        return None
    try:
        dt = datetime.fromisoformat(val)
        return dt.replace(tzinfo=None) if dt.tzinfo is None else dt.astimezone(timezone.utc).replace(tzinfo=None)
    except ValueError:
        pass
    m = _LEGACY_TIME_RE.search(val)
    if not m:
        return None
    hh = int(m.group(2)) % 12 + (12 if m.group(4) == "PM" else 0)
    try:
        return datetime.fromisoformat(f"{m.group(1)}T{hh:02d}:{m.group(3)}:00") if 1 <= int(m.group(2)) <= 12 else None
    except ValueError:
        return None


def _mask(text: str, secrets: List[str]) -> str:
    out = text
    for sv in sorted({x for x in secrets if x}, key=lambda x: (-len(x), x)):
        out = out.replace(sv, "\u2588")
    return out


def _group_signatures(turns: List[Dict[str, Any]], questions: List[Dict[str, Any]]) -> Dict[str, Tuple]:
    """Structure of each fact group with its own attribute/value strings masked."""
    secrets: Dict[str, List[str]] = {}
    fact_turns: Dict[str, List[Dict[str, Any]]] = {}
    for t in turns:
        md = t.get("metadata", {}) or {}
        fg = md.get("fact_group_id")
        if not fg or not md.get("evidence_group_id"):
            continue
        fact_turns.setdefault(fg, []).append(t)
        vals = md.get("value")
        vals = vals if isinstance(vals, list) else [vals]
        secrets.setdefault(fg, []).extend([md.get("attribute")] + [v for v in vals if isinstance(v, str)])
    q_by_fg: Dict[str, List[Dict[str, Any]]] = {}
    for q in questions:
        fg = q.get("fact_group_id")
        if fg:
            q_by_fg.setdefault(fg, []).append(q)
            secrets.setdefault(fg, []).extend([x for x in q.get("required_facts", []) + q.get("forbidden_terms", [])
                                               if isinstance(x, str)])
    sigs: Dict[str, Tuple] = {}
    for fg in set(fact_turns) | set(q_by_fg):
        sec = [x for x in secrets.get(fg, []) if isinstance(x, str)]
        t_sig = tuple(((t.get("metadata", {}) or {}).get("fact_op"), _mask(t.get("text", ""), sec))
                      for t in fact_turns.get(fg, []))
        q_sig = tuple(sorted((q.get("question_type", ""), _mask(q.get("question", ""), sec),
                              len(q.get("required_evidence_groups", [])))
                             for q in q_by_fg.get(fg, [])))
        sigs[fg] = (t_sig, q_sig)
    return sigs


def _template_families(turns: List[Dict[str, Any]], questions: List[Dict[str, Any]],
                       stratum_groups: Dict[str, Set[str]], ratio: float = 0.9) -> Dict[str, int]:
    all_secrets: List[str] = []
    for t in turns:
        md = t.get("metadata", {}) or {}
        vals = md.get("value")
        vals = vals if isinstance(vals, list) else [vals]
        all_secrets.extend([x for x in [md.get("attribute")] + vals if isinstance(x, str)])
    for q in questions:
        all_secrets.extend([x for x in q.get("required_facts", []) + q.get("forbidden_terms", []) if isinstance(x, str)])
    texts: Dict[str, Set[str]] = {}
    for t in turns:
        md = t.get("metadata", {}) or {}
        if md.get("fact_group_id") and md.get("evidence_group_id"):
            texts.setdefault(md["fact_group_id"], set()).add("T:" + _mask(t.get("text", ""), all_secrets))
    for q in questions:
        if q.get("fact_group_id") and len(q.get("required_evidence_groups", [])) < 2:
            texts.setdefault(q["fact_group_id"], set()).add("Q:" + _mask(q.get("question", ""), all_secrets))
    out: Dict[str, int] = {}
    for st, fgs in sorted(stratum_groups.items()):
        fl = sorted(fgs)
        parent = {g: g for g in fl}

        def find(x: str) -> str:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        for i, a in enumerate(fl):
            for b in fl[i + 1:]:
                if find(a) == find(b):
                    continue
                ta, tb = texts.get(a, set()), texts.get(b, set())
                linked = bool(ta & tb)
                if not linked:
                    for x in ta:
                        for y in tb:
                            if x[:2] == y[:2] and difflib.SequenceMatcher(None, x, y).ratio() >= ratio:
                                linked = True
                                break
                        if linked:
                            break
                if linked:
                    parent[find(a)] = find(b)
        out[st] = len({find(g) for g in fl})
    return out


def audit_dataset_file(
    dataset_path: Path,
    datasets_root: Optional[Path] = None,
    recent_window_turns: int = 4,
    min_groups_per_stratum: int = 20,
) -> DatasetAuditReport:
    """Audit any benchmark suite JSON for per-stratum >=20 fact groups, window escape, and zero-context leaks."""
    data = read_dataset(dataset_path)
    return audit_dataset(data, dataset_path, datasets_root, recent_window_turns, min_groups_per_stratum)


def audit_dataset(
    data: Dict[str, Any],
    dataset_path: Path = Path("main_suite.json"),
    datasets_root: Optional[Path] = None,
    recent_window_turns: int = 4,
    min_groups_per_stratum: int = 20,
) -> DatasetAuditReport:
    turns: List[Dict[str, Any]] = data.get("turns", [])
    questions: List[Dict[str, Any]] = data.get("questions", [])

    # Historical plans must not be replaced with a newer revision of the same group.
    # Keep support for the standalone hand-built, single-subject audit fixtures.
    from bisect import bisect_right
    from harness.context_tap import EvidenceIndex
    subjects_in_plan = {q.get("subject_id") for q in questions}
    default = next(iter(subjects_in_plan)) if len(subjects_in_plan) == 1 else None
    events = [{"subject_id": default, **t} for t in turns]
    index = EvidenceIndex.from_suite_turns(events)
    positions = {}
    for i, turn in enumerate(events, 1):
        positions.setdefault(turn["subject_id"], []).append(i)

    inside_all_types: List[str] = []
    invalid_cutoffs = [q['qid'] for q in questions if type(q.get('cutoff_turn')) is not int
                       or not 1 <= q['cutoff_turn'] <= len(turns)]

    # 2. Check per-stratum fact groups, question types, multi-hop, paraphrase pairs
    fact_groups: Set[str] = set()
    stratum_groups: Dict[str, Set[str]] = {}
    qtype_counts: Dict[str, int] = {}
    multihop = 0
    paraphrase_pairs = 0
    paraphrases = paraphrase_qids(data)
    zero_context_leak_qids: List[str] = []
    inside_recent_window_qids: List[str] = []
    missing_evidence_group_qids: List[str] = []

    for q in questions:
        fg = q.get("fact_group_id", "")
        st = q.get("stratum_id", "default")
        if fg:
            fact_groups.add(fg)
            stratum_groups.setdefault(st, set()).add(fg)
        qt = q.get("question_type", "unknown")
        qtype_counts[qt] = qtype_counts.get(qt, 0) + 1

        req_evs = q.get("required_evidence_groups", [])
        if len(req_evs) >= 2:
            multihop += 1
        if q.get("qid") in paraphrases and q.get("paired_origin_qid"):
            paraphrase_pairs += 1

        # Zero-context leak check: does the question prompt itself already reveal all required_facts?
        req_facts = q.get("required_facts", [])
        q_text = q.get("question", "")
        if qt != "conflict" and req_facts and all(f in q_text for f in req_facts):
            zero_context_leak_qids.append(q["qid"])

        # Check the same authorized, active or explicitly historical records as replay.
        cutoff = 0 if q["qid"] in invalid_cutoffs else q["cutoff_turn"]
        subject = q.get("subject_id")
        own = positions.get(subject, [])
        end = bisect_right(own, cutoff)
        recent = set(own[max(0, end - recent_window_turns):end])
        history = q.get("historical_evidence_turn_ids", {})
        for ev in req_evs:
            try:
                records = (index.historical_evidence(ev, cutoff, subject, history[ev]) if ev in history
                           else index.active_evidence(ev, cutoff, subject))
            except (ValueError, TypeError):
                records = []
            if not records:
                missing_evidence_group_qids.append(f"{q['qid']}:{ev}")
                continue
            if all(r.turn_index in recent for r in records):
                gap = cutoff - max(r.turn_index for r in records)
                inside_all_types.append(f"{q['qid']}:{ev}(type={qt},gap={gap})")
                if qt == "answerable":
                    inside_recent_window_qids.append(f"{q['qid']}:{ev}(gap={gap})")

    fact_groups_by_stratum = {st: len(fgs) for st, fgs in sorted(stratum_groups.items())}
    strata_below_20 = [
        f"{st}({cnt}<{min_groups_per_stratum})"
        for st, cnt in fact_groups_by_stratum.items()
        if cnt < min_groups_per_stratum
    ]
    missing_qtypes = sorted(_REQUIRED_QTYPES - set(qtype_counts.keys()))

    # 3. Cross-split fact-group leakage check (when auditing inside datasets_root)
    cross_leaks: List[str] = []
    if datasets_root is not None and datasets_root.exists():
        try:
            check_no_cross_split_fact_group_leakage(datasets_root)
        except Exception as exc:  # noqa: BLE001
            cross_leaks.append(str(exc))

    # 4. v0.2.2 honest labelling: structural distinctness, per-C-subitem groups, subjects, noise, time
    sigs = _group_signatures(turns, questions)
    distinct_by_stratum: Dict[str, int] = {}
    clones_by_stratum: Dict[str, int] = {}
    largest_cluster = 0
    for st, fgs in sorted(stratum_groups.items()):
        clusters: Dict[Tuple, int] = {}
        for fg in fgs:
            clusters[sigs.get(fg, ("<none>", fg))] = clusters.get(sigs.get(fg, ("<none>", fg)), 0) + 1
        distinct_by_stratum[st] = len(clusters)
        clones_by_stratum[st] = sum(c for c in clusters.values() if c > 1)
        largest_cluster = max([largest_cluster] + list(clusters.values()))
    strata_below_distinct = [f"{st}({n}<{min_groups_per_stratum})" for st, n in distinct_by_stratum.items()
                             if n < min_groups_per_stratum]
    c_sub: Dict[str, Dict[str, Set[str]]] = {
        st: {k: set() for k in ("C_grounded", "C_uncertainty", "C_boundary")} for st in stratum_groups
    }
    subjects: Dict[str, Set[str]] = {}
    for q in questions:
        st = q.get("stratum_id", "default")
        sub = _C_SUBITEM_OF.get(q.get("question_type", ""))
        if sub and q.get("fact_group_id"):
            c_sub[st][sub].add(q["fact_group_id"])
        if q.get("subject_id"):
            subjects.setdefault(st, set()).add(q["subject_id"])
    c_sub_counts = {st: {k: len(v) for k, v in d.items()} for st, d in sorted(c_sub.items())}
    c_sub_below = [f"{st}:{k}({n}<{min_groups_per_stratum})" for st, d in c_sub_counts.items() for k, n in d.items()
                   if n < min_groups_per_stratum]
    noise_texts = [t.get("text", "") for t in turns if not (t.get("metadata", {}) or {}).get("evidence_group_id")]
    regressions = unparseable = 0
    prev: Optional[datetime] = None
    for t in turns:
        cur = _parse_logical_time(t.get("logical_time"))
        if cur is None:
            unparseable += 1
            continue
        if prev is not None and cur < prev:
            regressions += 1
        prev = cur
    families = _template_families(turns, questions, stratum_groups)
    strata_below_families = [f"{st}({n}<{min_groups_per_stratum})" for st, n in families.items()
                             if n < min_groups_per_stratum]
    warnings: List[str] = []
    if invalid_cutoffs:
        warnings.append(f"invalid_cutoffs={invalid_cutoffs}")
    if strata_below_families:
        warnings.append(f"template_families: groups sharing (near-)identical masked templates leave fewer than "
                        f"{min_groups_per_stratum} independent template families in {strata_below_families}")
    if inside_all_types:
        warnings.append(f"recent_window_all_types: {len(inside_all_types)} evidence refs within {recent_window_turns} turns of cutoff")
    if strata_below_distinct:
        warnings.append(f"template_clones: structurally distinct groups below {min_groups_per_stratum} in {strata_below_distinct}")
    if c_sub_below:
        warnings.append(f"c_subitem_groups_below_min: {c_sub_below}")
    single_subject = [st for st in stratum_groups if len(subjects.get(st, ())) < 2]
    if single_subject:
        warnings.append(f"single_subject_strata: {sorted(single_subject)}")
    diverse_noise = bool(noise_texts) and len(set(noise_texts)) >= 0.5 * len(noise_texts)
    if noise_texts and not diverse_noise:
        warnings.append(f"noise_reuse: {len(set(noise_texts))} distinct of {len(noise_texts)} noise turns")
    if regressions:
        warnings.append(f"logical_time_regressions={regressions}")

    meets_per_stratum_20 = bool(fact_groups_by_stratum) and (len(strata_below_20) == 0)
    passed = (
        meets_per_stratum_20 and not invalid_cutoffs
        and len(missing_qtypes) == 0
        and len(zero_context_leak_qids) == 0
        and len(inside_recent_window_qids) == 0
        and len(missing_evidence_group_qids) == 0
        and len(cross_leaks) == 0
    )

    rel_display = str(dataset_path)
    if datasets_root is not None:
        try:
            rel_display = str(dataset_path.relative_to(datasets_root.parent))
        except ValueError:
            pass

    formal_independence_ready = bool(
        passed and not invalid_cutoffs and not strata_below_distinct and not c_sub_below
        and regressions == 0 and unparseable == 0
        and not strata_below_families and not inside_all_types and not single_subject and diverse_noise
    )
    qualification_status = (
        "failed" if not passed else ("formal_ready" if formal_independence_ready else "structure_only")
    )

    return DatasetAuditReport(
        dataset_path=rel_display,
        total_turns=len(turns),
        total_questions=len(questions),
        independent_fact_groups=len(fact_groups),
        fact_groups_by_stratum=fact_groups_by_stratum,
        strata_below_20_groups=strata_below_20,
        meets_v021_min_20_groups=meets_per_stratum_20,
        question_type_counts=qtype_counts,
        missing_question_types=missing_qtypes,
        multihop_questions=multihop,
        paraphrase_pairs=paraphrase_pairs,
        zero_context_leak_qids=zero_context_leak_qids,
        inside_recent_window_qids=inside_recent_window_qids,
        missing_evidence_group_qids=missing_evidence_group_qids,
        cross_split_leaks=cross_leaks,
        passed=passed,
        distinct_group_structures_by_stratum=distinct_by_stratum,
        template_clone_groups_by_stratum=clones_by_stratum,
        largest_template_clone_cluster=largest_cluster,
        strata_below_min_distinct_structures=strata_below_distinct,
        c_subitem_groups_by_stratum=c_sub_counts,
        c_subitem_strata_below_min=c_sub_below,
        subjects_by_stratum={st: len(v) for st, v in sorted(subjects.items())},
        noise_turns=len(noise_texts),
        noise_distinct_texts=len(set(noise_texts)),
        logical_time_regressions=regressions,
        logical_time_unparseable=unparseable,
        formal_independence_ready=formal_independence_ready,
        independence_warnings=warnings,
        template_families_by_stratum=families,
        strata_below_min_template_families=strata_below_families,
        inside_recent_window_all_types_qids=inside_all_types,
        qualification_status=qualification_status,
    )


def audit_main_dataset(
    root: Path,
    recent_window_turns: int = 4,
) -> DatasetAuditReport:
    """Audit dev/main_suite.json for per-stratum >=20 fact groups, window escape, and zero-context leaks."""
    main_path = root / "datasets" / "dev" / "main_suite.json"
    return audit_dataset_file(
        dataset_path=main_path,
        datasets_root=root / "datasets",
        recent_window_turns=recent_window_turns,
        min_groups_per_stratum=20,
    )
