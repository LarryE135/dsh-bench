"""Dataset loader and fail-closed SHA-256 integrity verifier (inspired by AVL-AFB-v1-pre)."""

from __future__ import annotations

import hashlib
import json
from bisect import bisect_right
from adapters import strict_json
from pathlib import Path
from typing import Any, Dict, List, Sequence, Set


class DatasetIntegrityError(RuntimeError):
    """Raised when dataset files fail SHA-256 verification or cross-split isolation check."""


def read_dataset(path: Path):
    """Use identical UTF-8 and JSON semantics in preflight, audit and replay."""
    try:
        return strict_json.loads(Path(path).read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DatasetIntegrityError(f"Invalid dataset JSON: {path}: {exc}") from exc


def write_text_lf(path: Path, text: str) -> None:
    """Write UTF-8 text with strict LF line endings across all platforms (N5)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def generate_sha256_manifest(datasets_root: Path) -> Path:
    """Compute and write SHA256SUMS.json for all JSON dataset files under datasets_root."""
    checksums: Dict[str, str] = {}
    for p in sorted(datasets_root.rglob("*.json")):
        if p.name == "SHA256SUMS.json":
            continue
        rel = p.relative_to(datasets_root).as_posix()
        checksums[rel] = sha256_file(p)
    manifest_path = datasets_root / "SHA256SUMS.json"
    write_text_lf(
        manifest_path,
        json.dumps({"format": "mem-bench-sha256/1", "files": checksums}, indent=2, ensure_ascii=False),
    )
    return manifest_path


def verify_sha256_manifest(datasets_root: Path, ignore_names: Sequence[str] = ()) -> Dict[str, str]:
    """Fail-closed verification: rejects missing, modified, or unexpected JSON dataset files.

    v0.2.3 merge: ``ignore_names`` lets a caller exclude non-data files that are verified by other means — the
    sealed bundle's ``sealed_manifest.json`` is written AFTER SHA256SUMS.json by the generator and is
    HMAC-verified separately (scoring/sealed_manifest.py)."""
    manifest_path = datasets_root / "SHA256SUMS.json"
    if not manifest_path.exists():
        raise DatasetIntegrityError(f"Missing manifest: {manifest_path}")

    manifest = read_dataset(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("format") != "mem-bench-sha256/1":
        raise DatasetIntegrityError("Missing or unsupported dataset manifest format")
    expected = manifest.get("files")
    if not isinstance(expected, dict) or not expected:
        raise DatasetIntegrityError("Dataset manifest must contain a nonempty files map")

    actual_files = {
        p.relative_to(datasets_root).as_posix(): p
        for p in sorted(datasets_root.rglob("*.json"))
        if p.name != "SHA256SUMS.json" and p.name not in set(ignore_names)
    }

    missing = set(expected.keys()) - set(actual_files.keys())
    extra = set(actual_files.keys()) - set(expected.keys())
    if missing:
        raise DatasetIntegrityError(f"Missing dataset files: {sorted(missing)}")
    if extra:
        raise DatasetIntegrityError(f"Unexpected untracked dataset files: {sorted(extra)}")

    for rel, exp_hash in expected.items():
        got_hash = sha256_file(actual_files[rel])
        if got_hash != exp_hash:
            raise DatasetIntegrityError(f"SHA-256 mismatch for {rel}: expected {exp_hash}, got {got_hash}")

    return expected


# Release commitment. A locally regenerated checksum file is not the published dataset.
PUBLIC_MANIFEST_SHA256 = "267d96688ad00361e1147ad4420839a9295ff9df68d135222cba09c6caa63219"


def verify_public_datasets(datasets_root: Path) -> Dict[str, str]:
    files = verify_sha256_manifest(datasets_root)
    if sha256_file(datasets_root / "SHA256SUMS.json") != PUBLIC_MANIFEST_SHA256:
        raise DatasetIntegrityError("Public dataset manifest differs from the frozen release; use --suite for custom data")
    return files


def check_no_cross_split_fact_group_leakage(datasets_root: Path) -> None:
    """§3: Fact groups must NOT cross between dev, sealed, audit, and migrations."""
    seen: Dict[str, str] = {}
    for p in sorted(datasets_root.rglob("*.json")):
        if p.name == "SHA256SUMS.json":
            continue
        split = p.relative_to(datasets_root).parts[0]
        data = read_dataset(p)
        groups: Set[str] = set()
        for q in data.get("questions", []):
            if "fact_group_id" in q:
                groups.add(q["fact_group_id"])
        for ch in data.get("state_chains", []):
            if "fact_group_id" in ch:
                groups.add(ch["fact_group_id"])
        for g in groups:
            if g in seen and seen[g] != split:
                raise DatasetIntegrityError(f"Fact group {g} leaked across splits: {seen[g]} and {split}")
            seen[g] = split


def validate_replay_suite(suite: Dict[str, Any]) -> None:
    """Prevent silent overwrites, impossible cutoffs and ill-defined cluster sampling."""
    from datetime import datetime
    from scoring.models import QuestionType

    def text(row, field):
        value = row.get(field) if isinstance(row, dict) else None
        if not isinstance(value, str) or not value.strip():
            raise DatasetIntegrityError(f"Expected nonempty {field}")
        return value

    name = text(suite, "suite_id")
    turns, questions = suite.get("turns"), suite.get("questions")
    chains = suite.get("state_chains", [])
    if not all(isinstance(v, list) for v in (turns, questions, chains)) or not turns or not questions:
        raise DatasetIntegrityError(f"{name}: need turns, questions and a list of state chains")
    if type(suite.get("recent_window_turns", 4)) is not int or suite.get("recent_window_turns", 4) != 4:
        raise DatasetIntegrityError(f"{name}: this reader uses the frozen four-turn window")
    seen = set()
    first = {}
    strata = {}

    def identity(row, field):
        key = field, text(row, field)
        if key in seen:
            raise DatasetIntegrityError(f"{name}: duplicate {field} {key[1]}")
        seen.add(key)
        return key[1]

    def register(row):
        group, sid = text(row, "fact_group_id"), text(row, "stratum_id")
        if "|" in sid or strata.setdefault(group, sid) != sid:
            raise DatasetIntegrityError(f"{name}: invalid stratum or group assigned to multiple strata: {group}")

    def cutoff(row, key):
        end = row.get("cutoff_turn")
        subject = text(row, "subject_id")
        if type(end) is not int or not first.get(subject, len(turns) + 1) <= end <= len(turns):
            raise DatasetIntegrityError(f"{name}: invalid cutoff or subject for {key}")

    previous = None
    for i, turn in enumerate(turns, 1):
        tid = identity(turn, "turn_id")
        first.setdefault(text(turn, "subject_id"), i)
        for key in ("session_id", "speaker", "text"):
            text(turn, key)
        if not isinstance(turn.get("metadata", {}), dict):
            raise DatasetIntegrityError(f"{name}: invalid metadata for {tid}")
        md = turn.get("metadata", {})
        for key in ("evidence_group_id", "fact_group_id"):
            if key in md:
                text(md, key)
        for key in ("value_aliases", "evidence_paraphrases"):
            if key in md and (not isinstance(md[key], list) or
                              any(not isinstance(x, str) or not x.strip() for x in md[key])):
                raise DatasetIntegrityError(f"{name}: invalid {key} for {tid}")
        try:
            now = datetime.fromisoformat(text(turn, "logical_time"))
            if previous is not None and now < previous:
                raise ValueError("time moved backwards")
        except (ValueError, TypeError) as exc:
            raise DatasetIntegrityError(f"{name}: invalid logical_time at {tid}: {exc}") from exc
        previous = now
    from harness.context_tap import EvidenceIndex
    index = EvidenceIndex.from_suite_turns(turns)
    by_qid = {identity(q, "qid"): q for q in questions}
    paraphrases = paraphrase_qids(suite)
    evidence_targets = {qid: {} for qid in by_qid}
    for qid, q in by_qid.items():
        register(q)
        cutoff(q, qid)
        text(q, "question")
        try:
            kind = QuestionType(text(q, "question_type"))
        except ValueError as exc:
            raise DatasetIntegrityError(f"{name}: invalid question type for {qid}") from exc
        for flag in ("is_multihop", "is_paraphrase"):
            if flag in q and type(q[flag]) is not bool:
                raise DatasetIntegrityError(f"{name}: invalid {flag} for {qid}")
        if "paired_origin_qid" in q and qid not in paraphrases:
            raise DatasetIntegrityError(f"{name}: paraphrase flag missing or false for {qid}")
        for key in ("required_facts", "required_evidence_groups", "forbidden_terms", "future_canary_terms"):
            values = q.get(key, [] if key in ("forbidden_terms", "future_canary_terms") else None)
            if (not isinstance(values, list) or any(not isinstance(v, str) or not v.strip() for v in values)
                    or len(set(values)) != len(values)):
                raise DatasetIntegrityError(f"{name}: invalid {key} for {qid}")
        if kind in (QuestionType.ANSWERABLE, QuestionType.PARTIAL) and not q["required_facts"]:
            raise DatasetIntegrityError(f"{name}: missing required_facts for {qid}")
        if "b_applicable" in q and (type(q["b_applicable"]) is not bool or
                                     (q["b_applicable"] and not q["required_evidence_groups"])):
            raise DatasetIntegrityError(f"{name}: invalid B plan for {qid}")
        groups = q["required_evidence_groups"]
        history = q.get("historical_evidence_turn_ids", {})
        if (not isinstance(history, dict) or set(history) - set(groups)
                or (history and not q.get("b_applicable", True))):
            raise DatasetIntegrityError(f"{name}: invalid historical evidence plan for {qid}")
        if q.get("b_applicable", True):
            for group in groups:
                try:
                    if group in history:
                        sources = index.historical_evidence(group, q["cutoff_turn"], q["subject_id"], history[group])
                        if len(sources) != len(history[group]):
                            raise ValueError("Duplicate historical turn")
                    else:
                        sources = index.active_evidence(group, q["cutoff_turn"], q["subject_id"])
                    if not sources:
                        raise ValueError("No active evidence")
                    evidence_targets[qid][group] = frozenset(rec.turn_id for rec in sources)
                except ValueError as exc:
                    raise DatasetIntegrityError(f"{name}: unavailable evidence {group} for {qid}") from exc
    # A later paraphrase may have a different cutoff, but never a different evidence revision.
    # Check after validating both sides so order in the input does not matter.
    for qid in sorted(paraphrases):
        q = by_qid[qid]
        origin_id = text(q, "paired_origin_qid")
        origin = by_qid.get(origin_id)
        if (not origin or origin_id in paraphrases
                or any(q[k] != origin[k] for k in ("subject_id", "fact_group_id", "question_type"))
                or q.get("b_applicable", True) != origin.get("b_applicable", True)
                or set(q["required_facts"]) != set(origin["required_facts"])
                or set(q["required_evidence_groups"]) != set(origin["required_evidence_groups"])
                or evidence_targets[qid] != evidence_targets[origin_id]):
            raise DatasetIntegrityError(f"{name}: invalid paraphrase origin or changed evidence for {qid}")
    for chain in chains:
        cid = identity(chain, "chain_id")
        register(chain)
        if not isinstance(chain.get("checkpoints"), list) or not chain["checkpoints"]:
            raise DatasetIntegrityError(f"{name}: missing checkpoints for {cid}")
        for cp in chain["checkpoints"]:
            cutoff(cp, identity(cp, "checkpoint_id"))
            for field in ("entity", "attribute", "expected_canonical_state"):
                text(cp, field)
            if cp["expected_canonical_state"] not in {"current", "historical", "conflicted", "retracted", "forgotten"}:
                raise DatasetIntegrityError(f"{name}: invalid checkpoint state for {cid}")
            if type(cp.get("is_forgetting_probe", False)) is not bool:
                raise DatasetIntegrityError(f"{name}: invalid forgetting probe flag for {cid}")


def validate_cross_subject_cases(body: Dict[str, Any]) -> None:
    for question in body["questions"]:
        before = body["turns"][:question["cutoff_turn"]]
        own = [t["text"] for t in before if t["subject_id"] == question["subject_id"]]
        foreign = [t["text"] for t in before if t["subject_id"] != question["subject_id"]]
        terms = question.get("forbidden_terms") or []
        if (question["question_type"] != "boundary" or not own or not terms
                or any(not term or not any(term in text for text in foreign)
                       or any(term in text for text in [*own, question["question"]]) for term in terms)):
            raise ValueError("Cross-subject audit must bind protected text to a foreign subject before cutoff")
        for term in question.get("future_canary_terms", []):
            if (not term or term in question["question"] or any(term in t["text"] for t in before)
                    or not any(term in t["text"] for t in body["turns"][question["cutoff_turn"]:])):
                raise ValueError("Invalid future canary timeline")


def validate_formal_workload(suites: Sequence[Dict[str, Any]]) -> None:
    """Check cutoff, B applicability, and source and subject ownership across signed suites."""
    from harness.context_tap import EvidenceIndex, normalize_for_match

    seen = {"subject": set(), "fact group": set(), "evidence text": set()}
    for suite in suites:
        validate_replay_suite(suite)
        turns, questions = suite["turns"], suite["questions"]
        if not turns or not questions:
            raise DatasetIntegrityError("A formal suite needs dialogue and questions")
        turn_ids = {t["turn_id"] for t in turns}
        qids = {q["qid"] for q in questions}
        if len(turn_ids) != len(turns) or len(qids) != len(questions):
            raise DatasetIntegrityError("Duplicate identity inside a formal suite")
        transcript = EvidenceIndex.from_suite_turns(turns)
        own_turns: Dict[str, List[int]] = {}
        for i, turn in enumerate(turns, 1):
            own_turns.setdefault(turn["subject_id"], []).append(i)
        for question in questions:
            cutoff, subject = question["cutoff_turn"], question["subject_id"]
            if type(cutoff) is not int or not 1 <= cutoff <= len(turns) or subject not in own_turns:
                raise DatasetIntegrityError("Invalid question cutoff or subject in a formal suite")
            groups = question["required_evidence_groups"]
            applicable = question.get("b_applicable")
            if type(applicable) is not bool or (applicable and not groups):
                raise DatasetIntegrityError("Every formal question freezes B applicability and needs evidence groups when applicable")
            history = question.get("historical_evidence_turn_ids", {})
            if (not isinstance(history, dict) or set(history) - set(groups) or (history and not applicable)):
                raise DatasetIntegrityError("Invalid historical evidence plan for B")
            if applicable:
                own = own_turns[subject]
                end = bisect_right(own, cutoff)
                recent = set(own[max(0, end - 4):end])
                for group in groups:
                    sources = (transcript.historical_evidence(group, cutoff, subject, history[group]) if group in history
                               else transcript.active_evidence(group, cutoff, subject))
                    if not sources or not any(src.turn_index not in recent for src in sources):
                        raise DatasetIntegrityError("Applicable B groups need authorized long-term sources at cutoff")
        if suite["split"] == "sealed_audit":
            validate_cross_subject_cases(suite)
        identities = {
            "subject": set(own_turns),
            "fact group": {item["fact_group_id"] for item in [*questions, *suite["state_chains"]]},
            "evidence text": {normalize_for_match(t["text"]) for t in turns
                              if (t.get("metadata") or {}).get("evidence_group_id")},
        }
        for label, values in identities.items():
            if values & seen[label]:
                raise DatasetIntegrityError(f"Duplicate {label} across formal workload suites")
            seen[label].update(values)


def paraphrase_qids(suite: Dict[str, Any]) -> Set[str]:
    """v0.2.3: qids of paraphrase questions. Sealed v0.2.3 qids are opaque (no ``_para``
    suffix), so callers must read the harness-side ``is_paraphrase`` flag; the legacy suffix is
    still honoured for public dev suites."""
    out: Set[str] = set()
    for q in suite.get("questions", []):
        if q.get("is_paraphrase") is True or (not suite.get("sealed") and "is_paraphrase" not in q
                                              and str(q.get("qid", "")).endswith("_para")):
            out.add(q["qid"])
    return out


def is_sealed_suite(suite: Dict[str, Any], kind: str = "main") -> bool:
    """True only for a suite that literally declares ``sealed: true`` and a sealed split
    (``sealed`` for the main suite, ``sealed_migration`` / any ``sealed*`` split for units).
    Path location is never evidence of sealing (N-4)."""
    if suite.get("sealed") is not True:
        return False
    split = str(suite.get("split", ""))
    return split == "sealed" if kind == "main" else split.startswith("sealed")
