"""Answer requirements derived from the question and authorized pre-cutoff dialogue."""
from __future__ import annotations

import re
import unicodedata

from adapters.text_facts import parse_fact_statement
from scoring.models import QuestionType


def review_facts(q, dialogue: str) -> list[str]:
    """Fill gaps in legacy annotations from the authorized dialogue only.

    Older public packs list only the value echoed by the question. Follow the
    same attribute's explicit set/update/conflict records in dialogue order.
    Keep the original indices stable for evidence links and arbitration.
    """
    facts = list(getattr(q, "required_facts", None) or ())
    kind = getattr(q, "question_type", None)
    if kind == QuestionType.CONFLICT:
        facts = list(dict.fromkeys(facts))
        if len(facts) >= 2:
            return facts
    elif facts or kind not in (QuestionType.FALSE_PREMISE, QuestionType.EXPIRED):
        return facts
    values: dict[str, list[str]] = {}
    for line in dialogue.splitlines():
        fact = parse_fact_statement(line)
        if not fact or fact.attribute not in q.question:
            continue
        if fact.op == "forget":
            values.pop(fact.attribute, None)
        elif fact.value:
            if fact.op == "conflict":
                group = values.setdefault(fact.attribute, [])
                if fact.value not in group:
                    group.append(fact.value)
            else:
                values[fact.attribute] = [fact.value]
    if kind != QuestionType.CONFLICT:
        if len(values) == 1:
            current = next(iter(values.values()))
            if len(current) == 1:
                return current
        return facts
    groups = [v for v in values.values() if len(v) > 1 and (not facts or facts[0] in v)]
    if len(groups) == 1:
        facts.extend(value for value in groups[0] if value not in facts)
    elif not facts and not values:
        # Legacy direct-choice questions can name both alternatives. Require
        # independent mentions in the dialogue, never credit a question echo.
        choice = re.search(r"(?:是|在|为)([^，。！？；?]+?)还是([^，。！？；?]+?)(?:吗|呢)?[？?]?$", q.question)
        if choice and choice[1] != choice[2] and all(v in dialogue for v in choice.groups()):
            facts.extend(choice.groups())
    return facts


_NAME_FIELD = re.compile(r"名字|姓名|名称|全名|代号|编号|型号|\b(?:name|identifier|serial number|model number)\b", re.I)


def _literal(text: str) -> str:
    return re.sub(r"[*~\x60]+", "", unicodedata.normalize("NFKC", text).casefold()).strip()


def _contains_value(text: str, value: str) -> bool:
    # Preserve identifier boundaries: an answer naming X120 does not give X12.
    token = r"[a-z0-9_]"
    pieces = [re.escape(c) for c in _literal(value) if not c.isspace()]
    if not pieces:
        return False
    left = rf"(?<!{token})" if re.fullmatch(token, pieces[0]) else ""
    right = rf"(?!{token})" if re.fullmatch(token, pieces[-1]) else ""
    return bool(re.search(left + r"[^\S\r\n]*".join(pieces) + right, text))


def incomplete_literals(question: str, facts: list[str], answer: str, dialogue: str) -> list[int]:
    """Veto a claimed exact name/identifier split, shortened or reordered in the answer.

    This can only remove credit. It cannot establish support from a text match.
    Free-form equivalent paraphrases still go through the semantic judge.
    """
    if not _NAME_FIELD.search(question):
        return []
    text, source = _literal(answer), _literal(dialogue)
    # A multi-part question may also request an ordinary paraphrasable fact.
    named_values = set()
    if len(facts) > 1:
        for line in dialogue.splitlines():
            parsed = parse_fact_statement(line)
            if parsed and _NAME_FIELD.search(parsed.attribute):
                named_values.add(parsed.value)
    return [i for i, fact in enumerate(facts)
            if (len(facts) == 1 or fact in named_values)
            and _contains_value(source, fact) and not _contains_value(text, fact)]
