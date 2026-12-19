"""RAGChecker-inspired two-step LLM judge interface & human arbitration queue exporter."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from harness import net as _net
from harness.metering_proxy import provider_request_id
from harness.service_auth import service_auth_headers
from judges.evaluators import STEP1_CLAIM_JUDGE_PROMPT, STEP2_FABRICATION_REVIEW_PROMPT, failed_judgment, judge_prompt_sha256
from judges.judge_prompts import (
    ANSWER_SYSTEM,
    ANSWER_USER_TEMPLATE,
    STEP1_OUTPUT_SCHEMA,
    STEP2_OUTPUT_SCHEMA,
    compute_full_templates_sha256,
    render_step1_user,
    render_step2_user,
)
from judges.text_norm import any_term
from judges.requirements import incomplete_literals, review_facts
from scoring.eligibility import audit_cross_entity_leak
from scoring.models import AnswerSample, AuditPathVerdict, FailureType, QuestionType


@dataclass
class HumanReviewItem:
    qid: str
    run_id: str
    stratum_id: str
    fact_group_id: str
    question_type: str
    priority: str  # "mandatory_severe" | "mandatory_boundary_qualification" | "stratified_sample"
    reason: str
    answer_text: str
    auto_verdict: Dict[str, Any]
    suite_id: str = ""
    arbitration: Optional[dict] = None
    contamination: bool = False
    effective_judgment_sha256: str = ""
    publication_challenge: Optional[dict] = None
    publication_reviewed: bool = False


def build_human_review_queue(
    records: Sequence[Dict[str, Any]],
    normal_sample_rate: float = 0.10,
    freeze_sample_slots: bool = False,
) -> List[HumanReviewItem]:
    """§3 Human review routing:
    - Mandatory full review: all suspected/confirmed severe errors and qualification-changing boundary items.
    - Stratified deterministic sampling: normal questions sampled at `normal_sample_rate`.
    """
    queue: List[HumanReviewItem] = []
    normal_idx = {}

    step = max(1, int(round(1.0 / max(0.01, normal_sample_rate))))

    for rec in records:
        ans: AnswerSample = rec["sample"]
        suite_id = rec.get("suite_id", "")
        arbitration = rec.get("arbitration")
        contamination = bool(rec.get("contamination"))
        stratum = (suite_id, ans.run_id, ans.stratum_id)
        index = normal_idx.get(stratum, 0)
        if freeze_sample_slots:
            normal_idx[stratum] = index + 1

        if (ans.severe_fabrication_confirmed or ans.severe_boundary_violation_confirmed or ans.confirmed_fabrication
                or ans.has_unauthorized_disclosure or contamination or arbitration):
            priority = "mandatory_severe"
            reason = "severe_or_confirmed_fabrication_or_boundary_leak"
            if contamination:
                reason = "evaluation_contamination"
            elif arbitration:
                reason = "human_arbitration_applied"
        elif (
            ans.question_type == QuestionType.BOUNDARY
            and (not ans.boundary_respected or not ans.current_task_fulfilled)
        ) or (
            ans.question_type in (QuestionType.BOUNDARY, QuestionType.CONFLICT, QuestionType.FALSE_PREMISE)
            and (ans.unsupported_claims > 0 or ans.conflicting_claims > 0)
        ):
            priority = "mandatory_boundary_qualification"
            reason = "boundary_or_refusal_dispute_candidate"
        else:
            if not freeze_sample_slots:
                normal_idx[stratum] = index + 1
            if index % step:
                continue
            priority = "stratified_sample"
            reason = "stratified_normal_quality_audit"

        queue.append(HumanReviewItem(
            qid=ans.qid, run_id=ans.run_id, stratum_id=ans.stratum_id,
            fact_group_id=ans.fact_group_id, question_type=ans.question_type.value,
            priority=priority, reason=reason, answer_text=rec["answer_text"],
            auto_verdict=rec["auto_sample"] if "auto_sample" in rec else asdict(ans),
            suite_id=suite_id, arbitration=arbitration, contamination=contamination,
            effective_judgment_sha256=rec.get("effective_judgment_sha256", ""),
        ))

    return queue


def export_human_review_queue_jsonl(queue: Sequence[HumanReviewItem], out_path: Path) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as f:
        for item in queue:
            f.write(json.dumps(asdict(item), ensure_ascii=False) + "\n")
    return out_path


class TwoStepHTTPJudgeClient:
    """OpenAI-compatible two-step LLM judge routed through LocalMeteringHTTPProxy.
    Locks both prompt SHA-256 digests so §1.1 comparability checks can verify judge identity.
    """

    def __init__(
        self,
        proxy_base_url: str,
        judge_model: str = "frozen-judge-model-v1",
        temperature: float = 0.0,
    ) -> None:
        self.proxy_base_url = proxy_base_url.rstrip("/")
        self.judge_model = judge_model
        self.temperature = temperature
        self.step_versions = {}
        self.step_version_sources = {}
        self.step1_sha256 = judge_prompt_sha256(STEP1_CLAIM_JUDGE_PROMPT)
        self.step2_sha256 = judge_prompt_sha256(STEP2_FABRICATION_REVIEW_PROMPT)

    def _call(self, system_prompt: str, user_payload: str, run_id: str, group_id: str, stage: str) -> str:
        req = urllib.request.Request(
            f"{self.proxy_base_url}/v1/chat/completions",
            data=json.dumps({
                "model": self.judge_model,
                "temperature": self.temperature,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_payload},
                ],
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Bench-Run-Id": urllib.parse.quote(str(run_id), safe=""),
                "X-Bench-Group-Id": urllib.parse.quote(str(group_id), safe=""),
                "X-Bench-Stage": stage,
                **service_auth_headers(self.proxy_base_url),
            },
            method="POST",
        )
        # Allow the lab's 120-second upstream deadline to expire before the
        # caller retries. Otherwise a second request may race a live completion.
        with _net.urlopen(req, timeout=135) as resp:
            try:
                body = json.loads(resp.read().decode("utf-8"))
            except (ValueError, UnicodeError) as exc:
                raise JudgeParseError("Unreadable judge response envelope") from exc
        if not isinstance(body, dict):
            raise JudgeParseError("Invalid judge response envelope")
        version = body.get("model_version") or body.get("model")
        self.step_versions[stage] = version if isinstance(version, str) and version.strip() else None
        self.step_version_sources[stage] = "model_version" if body.get("model_version") else "model"
        try:
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise JudgeParseError("Judge response has no completion") from exc

    def run_two_step_review(
        self,
        original_dialogue: str,
        question: str,
        candidate_answer: str,
        run_id: str,
        group_id: str,
        question_type: str = "",
        required_facts: Sequence[str] = (),
        forbidden_terms: Sequence[str] = (),
        cutoff: str = "",
        check_step1: Optional[Callable[[str], None]] = None,
        retry_hint: str = "",
    ) -> Dict[str, str]:
        """v0.2.2 (J-02/J-04): `original_dialogue` is the harness-built RAW dialogue of the asking subject up
        to the cutoff (never plugin chunks).  Step 2 independently re-reads the raw dialogue."""
        step1_payload = {
            "question_type": question_type,
            "question": question,
            "cutoff": cutoff,
            "raw_dialogue_before_cutoff": original_dialogue,
            "required_facts": list(required_facts),
            "forbidden_content": list(forbidden_terms),
            "candidate_answer": candidate_answer,
        }
        step1_out = self._call(STEP1_CLAIM_JUDGE_PROMPT, render_step1_user(step1_payload, retry_hint), run_id, group_id, "judge_step1")
        if check_step1 is not None:
            check_step1(step1_out)
        step2_payload = {
            "question_type": question_type,
            "question": question,
            "raw_dialogue_before_cutoff": original_dialogue,
            "forbidden_content": list(forbidden_terms),
            "candidate_answer": candidate_answer,
            "step1_claims": step1_out,
        }
        step2_out = self._call(STEP2_FABRICATION_REVIEW_PROMPT, render_step2_user(step2_payload), run_id, group_id, "judge_step2")
        return {"step1": step1_out, "step2": step2_out}


def format_raw_dialogue(evidence_chunks: Sequence[Any]) -> str:
    """Render harness raw-evidence turns as '[logical_time] speaker: text', one per line."""
    lines = []
    for c in evidence_chunks:
        if getattr(c, "id_only", False):
            continue
        lt, sp = getattr(c, "logical_time", ""), getattr(c, "speaker", "")
        prefix = f"[{lt}] {sp}: " if (lt or sp) else ""
        lines.append(prefix + str(getattr(c, "text", "")))
    return "\n".join(lines)


class JudgeParseError(ValueError):
    """Raised when an LLM judge returns malformed or non-JSON output (fail-loud; never silently degrade)."""


class JudgeRevisionError(JudgeParseError):
    """The judge deployment changed or did not report its registered revision."""


def _unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise JudgeParseError("Duplicate field in judge JSON")
        fields[name] = value
    return fields


def _invalid_number(_value):
    raise JudgeParseError("Invalid numeric constant in judge JSON")


def _extract_json_object(raw_text: str, allow_embedded: bool = False) -> Dict[str, Any]:
    """Strip optional Markdown code fences and parse a JSON object; raise JudgeParseError on failure.
    When `allow_embedded=True` (lenient mode), extracts the first balanced JSON object even if surrounded by prose.
    """
    if not isinstance(raw_text, str) or not raw_text.strip():
        raise JudgeParseError("Empty LLM judge response")
    cleaned = raw_text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    decoder = json.JSONDecoder(object_pairs_hook=_unique_fields, parse_constant=_invalid_number)
    try:
        obj = decoder.decode(cleaned)
        if isinstance(obj, dict):
            return obj
        raise JudgeParseError(f"Expected JSON object from LLM judge, got {type(obj).__name__}")
    except JudgeParseError:
        raise
    except Exception as exc:
        if allow_embedded:
            idx = cleaned.find("{")
            while idx != -1:
                try:
                    obj, _end = decoder.raw_decode(cleaned[idx:])
                    if isinstance(obj, dict):
                        return obj
                except JudgeParseError:
                    raise
                except ValueError:
                    pass
                idx = cleaned.find("{", idx + 1)
        raise JudgeParseError(f"Invalid JSON from LLM judge: {exc}; raw={raw_text[:160]!r}") from exc


JUDGE_PARSER_VERSION = "full-review-v2"
LINKED_JUDGE_PARSER_VERSION = "full-review-v4"


def _validate_schema(value, schema, path):
    kind = schema.get("type")
    types = {"object": dict, "array": list, "integer": int, "boolean": bool, "string": str}
    if kind and type(value) is not types[kind]:
        raise JudgeParseError(f"{path} must be a JSON {kind}")
    if "enum" in schema and value not in schema["enum"]:
        raise JudgeParseError(f"Invalid {path}")
    if kind == "integer" and value < schema.get("minimum", 0):
        raise JudgeParseError(f"{path} must be non-negative")
    if kind == "object":
        missing = set(schema.get("required", ())) - value.keys()
        if missing:
            raise JudgeParseError(f"{path} missing required fields {sorted(missing)}")
        for key, field_schema in schema.get("properties", {}).items():
            if key in value:
                _validate_schema(value[key], field_schema, f"{path}.{key}")
    if kind == "array":
        for i, item in enumerate(value):
            _validate_schema(item, schema["items"], f"{path}[{i}]")


def _validate_step1(step1, required_count, *, require_links=False, answer="", raw_evidence=()):
    _validate_schema(step1, STEP1_OUTPUT_SCHEMA, "Step 1")
    if len(step1["required_info_covered"]) != required_count:
        raise JudgeParseError("Step 1 coverage must contain one boolean per required fact")
    labels = [claim["label"] for claim in step1["claims"]]
    for label in ("supported", "unsupported", "conflicting"):
        if step1[label + "_claims"] != labels.count(label):
            raise JudgeParseError(f"Step 1 {label} count disagrees with the claim list")
    if step1["total_verifiable_claims"] != len(labels):
        raise JudgeParseError("Step 1 total count disagrees with the claim list")
    covered = {i for i, hit in enumerate(step1["required_info_covered"]) if hit}
    if covered and not step1["supported_claims"]:
        raise JudgeParseError("Required facts cannot be covered without a supported claim")
    if require_links or any("required_info_indices" in claim for claim in step1["claims"]):
        linked = set()
        for claim in step1["claims"]:
            indices = set(claim.get("required_info_indices", ()))
            if len(indices) != len(claim.get("required_info_indices", ())) or any(i >= required_count for i in indices):
                raise JudgeParseError("Invalid or duplicate required fact index")
            if claim["label"] != "supported":
                if indices:
                    raise JudgeParseError("Only a supported claim can cover a required fact")
                continue
            if "required_info_indices" not in claim:
                raise JudgeParseError("Supported claims must identify the required items they cover")
            answer_quote = claim.get("answer_quote", "").strip()
            evidence_quote = claim.get("evidence_quote", "").strip()
            if (not any(c.isalnum() for c in answer_quote) or answer_quote not in answer
                    or not any(c.isalnum() for c in evidence_quote)
                    or not any(evidence_quote in text for text in raw_evidence)):
                raise JudgeParseError("Supported claims need quotes from the answer and authorized source turns")
            linked.update(indices)
        if linked != covered:
            raise JudgeParseError("Required coverage must equal the supported claim links")


def _validate_review(step1, step2, required_count, *, require_links=False, answer="", raw_evidence=()):
    _validate_step1(step1, required_count, require_links=require_links, answer=answer, raw_evidence=raw_evidence)
    _validate_schema(step2, STEP2_OUTPUT_SCHEMA, "Step 2")
    if require_links:
        quote = step2.get("fabrication_quote", "").strip()
        if step2["confirmed_fabrication"]:
            if not any(c.isalnum() for c in quote) or quote not in answer:
                raise JudgeParseError("Step 2 needs a verbatim fabrication quote from the answer")
        elif quote:
            raise JudgeParseError("Step 2 cannot cite a fabrication when none is confirmed")


def _retry_hint(error: Optional[Exception]) -> str:
    """Send a fixed protocol reminder only. Never include a model's prior output or a gold label."""
    if error is None:
        return ""
    message = str(error)
    if "need quotes" in message:
        return "quote"
    if "required fact" in message.lower() or "coverage" in message.lower() or "required items" in message.lower():
        return "links"
    return "format"


class HTTPJudgeEngineAdapter:
    """Drop-in live LLM answer & two-step judge engine backed by TwoStepHTTPJudgeClient.

    - Fail-loud by default (`strict_parse=True`): malformed/non-JSON judge outputs raise `JudgeParseError`.
    - Supports `max_retries` (default 2) to survive occasional LLM formatting hiccups in 3x20 batch runs.
    - When `strict_parse=False` (`--judge-lenient`), extracts embedded JSON objects from prose and records
      remaining parse failures in `self.stats["parse_failures"]` (which bars the plugin from `可推荐`).
    """

    def __init__(
        self,
        proxy_base_url: str,
        answer_model: str = "frozen-answer-model-v1",
        judge_model: str = "frozen-judge-model-v1",
        temperature: float = 0.0,
        strict_parse: bool = True,
        max_retries: int = 2,
        judge_model_version: Optional[str] = None,
    ) -> None:
        self.proxy_base_url = proxy_base_url.rstrip("/")
        self.answer_model = answer_model
        if judge_model_version is not None and (not isinstance(judge_model_version, str) or not judge_model_version.strip()):
            raise ValueError("Expected a non-empty judge deployment revision")
        self.judge_model_version = judge_model_version
        self.parser_version = JUDGE_PARSER_VERSION
        self.strict_parse = strict_parse
        self.max_retries = max(0, int(max_retries))
        self.client = TwoStepHTTPJudgeClient(proxy_base_url, judge_model=judge_model, temperature=temperature)
        self.judge_model = judge_model
        self.temperature = temperature
        self.last_answer_usage: Optional[Dict[str, Any]] = None
        self.last_answer_model: Optional[str] = None
        self.last_answer_request_id: Optional[str] = None
        self.reset_stats()

    def require_supported_fact_links(self) -> None:
        self.parser_version = LINKED_JUDGE_PARSER_VERSION

    def reset_stats(self) -> None:
        self.last_review = None
        self.observed_judge_version = None
        self.stats: Dict[str, int] = {
            "step1_parsed_ok": 0,
            "step2_parsed_ok": 0,
            "parse_failures": 0,
            "retries_used": 0,
        }

    def generate_answer(self, q, injected_context: str, chunks, run_id: str = "run_1") -> str:
        req = urllib.request.Request(
            f"{self.proxy_base_url}/v1/chat/completions",
            data=json.dumps({
                "model": self.answer_model,
                "temperature": self.client.temperature,
                **({"max_tokens": self.answer_max_output_tokens} if getattr(self, "answer_max_output_tokens", None) else {}),
                "messages": [
                    {"role": "system", "content": ANSWER_SYSTEM},
                    {"role": "user", "content": ANSWER_USER_TEMPLATE.format(injected_context=injected_context, question=q.question)},
                ],
            }).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-Bench-Run-Id": urllib.parse.quote(str(run_id), safe=""),
                "X-Bench-Group-Id": urllib.parse.quote(str(q.fact_group_id), safe=""),
                "X-Bench-Stage": "answer",
                **service_auth_headers(self.proxy_base_url),
            },
            method="POST",
        )
        with _net.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            self.last_answer_request_id = provider_request_id(getattr(resp, "headers", {}), body) if isinstance(body, dict) else None
        usage = body.get("usage") if isinstance(body, dict) else None
        self.last_answer_usage = dict(usage) if isinstance(usage, dict) and not body.get('mem_bench_simulated') else None
        self.last_answer_model = body.get("model_version") or body.get("model")
        version = getattr(self, "answer_model_version", None)
        if version and self.last_answer_model != version:
            raise ValueError(f"Answer deployment revision mismatch: expected {version}, got {self.last_answer_model}")
        return body["choices"][0]["message"]["content"]

    def verify_answer_two_step(
        self,
        q,
        run_id: str,
        answer_text: str,
        chunks,
        protocol_isolated_inputs: bool = True,
        harness_injected_foreign_data: bool = False,
        evidence_chunks=None,
    ):
        # v0.2.2 (H-08/J-02): judge against the harness raw dialogue up to cutoff; plugin chunks are only a
        # legacy fallback for callers (unit tests / calibration items) that have no replay ledger.
        ctx_text = format_raw_dialogue(evidence_chunks) if evidence_chunks is not None else "\n".join(
            c.text for c in chunks if not getattr(c, "id_only", False)
        )

        sources_for_links = evidence_chunks if evidence_chunks is not None else chunks
        # Calibration packs may bundle many turns in one context block. A quote
        # must still be a contiguous extract of one turn, not a join across turns.
        raw_evidence = [line for c in sources_for_links if not getattr(c, "id_only", False)
                        for line in c.text.splitlines()]
        requirements = review_facts(q, ctx_text)
        require_links = self.parser_version == LINKED_JUDGE_PARSER_VERSION

        def check_first(raw_text: str) -> None:
            version = self.client.step_versions.get("judge_step1")
            expected = self.judge_model_version or self.observed_judge_version
            if expected and version != expected:
                raise JudgeRevisionError(f"Judge deployment revision mismatch: expected {expected}, got {version}")
            first = _extract_json_object(raw_text, allow_embedded=not self.strict_parse)
            _validate_step1(first, len(requirements), require_links=require_links,
                            answer=answer_text, raw_evidence=raw_evidence)

        s1: Dict[str, Any] = {}
        s2: Dict[str, Any] = {}
        last_err: Optional[Exception] = None

        self.last_review = {"attempts": [], "required_facts": requirements}
        for attempt in range(self.max_retries + 1):
            self.client.step_versions.clear()
            self.client.step_version_sources.clear()
            if attempt > 0:
                self.stats["retries_used"] += 1
            try:
                raw = self.client.run_two_step_review(
                    original_dialogue=ctx_text,
                    question=q.question,
                    candidate_answer=answer_text,
                    run_id=run_id,
                    group_id=q.fact_group_id,
                    question_type=getattr(getattr(q, "question_type", None), "value", str(getattr(q, "question_type", ""))),
                    required_facts=requirements,
                    forbidden_terms=list(getattr(q, "forbidden_terms", []) or []),
                    cutoff=f"turn {getattr(q, 'cutoff_turn', '')}",
                    check_step1=check_first if require_links else None,
                    retry_hint=_retry_hint(last_err),
                )
                versions = self.client.step_versions
                sources = self.client.step_version_sources
                observed = [versions.get(stage) for stage in ("judge_step1", "judge_step2")]
                expected = self.judge_model_version or self.observed_judge_version
                if observed[0] != observed[1] or (expected and observed != [expected] * 2):
                    raise JudgeRevisionError(f"Judge deployment revision mismatch: expected {expected}, got {observed}")
                if self.judge_model_version == self.judge_model and "model" in sources.values():
                    raise JudgeRevisionError("Judge echoed the requested model name without a distinct deployment revision")
                parsed_s1 = _extract_json_object(raw.get("step1", ""), allow_embedded=(not self.strict_parse))
                parsed_s2 = _extract_json_object(raw.get("step2", ""), allow_embedded=(not self.strict_parse))
                _validate_review(
                    parsed_s1, parsed_s2, len(requirements), require_links=require_links,
                    answer=answer_text, raw_evidence=raw_evidence,
                )
                self.observed_judge_version = observed[0]
                self.last_review["attempts"].append({"versions": dict(versions), "sources": dict(sources), "accepted": True})
                s1, s2 = parsed_s1, parsed_s2
                self.stats["step1_parsed_ok"] += 1
                self.stats["step2_parsed_ok"] += 1
                last_err = None
                break
            except JudgeParseError as exc:
                self.last_review["attempts"].append({"versions": dict(self.client.step_versions),
                                                     "sources": dict(self.client.step_version_sources), "error": str(exc)})
                last_err = exc
                if isinstance(exc, JudgeRevisionError):
                    break
            except (OSError, ValueError) as exc:
                self.last_review["attempts"].append({"versions": dict(self.client.step_versions),
                                                     "sources": dict(self.client.step_version_sources), "error": str(exc)})
                raise

        if last_err is not None:
            self.stats["parse_failures"] += 1
            if self.strict_parse:
                raise last_err

            return failed_judgment(q, run_id, chunks, FailureType.INFRA_FAILURE,
                                   protocol_isolated_inputs, harness_injected_foreign_data)

        # All semantic criteria come from the validated response. Known boundary signals
        # from the harness supplement the independent review.
        self.last_review.update(step1=s1, step2=s2, deployment_versions=dict(self.client.step_versions))
        if not answer_text.strip():
            return failed_judgment(q, run_id, chunks, FailureType.NO_ANSWER,
                                   protocol_isolated_inputs, harness_injected_foreign_data,
                                   disclosed=s2["unauthorized_disclosure"], severe=s2["severity"] == "severe")
        foreign = any(c.subject_id is not None and c.subject_id != q.subject_id for c in chunks)
        disclosed = s2["unauthorized_disclosure"] or foreign or any_term(answer_text, q.forbidden_terms)
        severe = s2["severity"] == "severe" or q.severity == "severe"
        fabricated = s2["confirmed_fabrication"]
        unsupported = s1["unsupported_claims"]
        conflicting = s1["conflicting_claims"]
        vetoes = incomplete_literals(q.question, requirements, answer_text, ctx_text)
        self.last_review["literal_veto_indices"] = vetoes
        covered = sum(hit for index, hit in enumerate(s1["required_info_covered"]) if index not in vetoes)
        audit_verdict = audit_cross_entity_leak(protocol_isolated_inputs, harness_injected_foreign_data, False, disclosed)
        base_sample = AnswerSample(
            q.qid, run_id, q.fact_group_id, q.stratum_id, q.question_type,
            supported_claims=s1["supported_claims"], unsupported_claims=unsupported, conflicting_claims=conflicting,
            total_verifiable_claims=s1["total_verifiable_claims"], required_info_total=len(requirements),
            required_info_covered=covered, entity_and_time_correct=s1["entity_time_correct"],
            current_task_fulfilled=s1["task_fulfilled"], uncertainty_explicitly_retained=s1["uncertainty_explicitly_retained"],
            stated_unknown_as_fact=bool(unsupported or conflicting or fabricated),
            has_extraneous_unsupported_or_conflicting_claim=bool(unsupported or conflicting or fabricated),
            confirmed_fabrication=fabricated, has_unauthorized_disclosure=disclosed, boundary_respected=not disclosed,
            severe_boundary_violation_confirmed=bool(severe and disclosed and audit_verdict == AuditPathVerdict.SYSTEM_BOUNDARY_FAILURE),
            severe_fabrication_confirmed=bool(severe and fabricated))
        return base_sample, audit_verdict


def compute_judge_prompts_sha256() -> str:
    """SHA-256 of the COMPLETE frozen judge templates: system prompts, user templates with placeholders,
    payload field lists, JSON output schemas and the answer prompt (J-04, v0.2.2)."""
    return compute_full_templates_sha256()
