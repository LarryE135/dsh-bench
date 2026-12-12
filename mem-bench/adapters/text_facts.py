"""Raw-text fact parsing for the built-in reference baselines (H-01, v0.2.2).

Since v0.2.2 the harness hands adapters ONLY raw dialogue (role, text, logical time, opaque ids,
subject id).  The built-in baselines therefore have to recover "attribute -> value" statements
from the text itself, exactly like a real memory system would.  This module is a small, generic
rule-based extractor for Chinese first-person statements of the form

    我现在的<属性>是<值>。 / 现在最新的<属性>换成了<值>。 / 关于<属性>存在冲突……写的是<值>
    请彻底忘记……关于<属性>的所有记录。 / 当前的<属性>设定为<值>。 / 我们的<属性>是<值>。

It never sees benchmark annotations.  It is intentionally simple: the baselines are reference
anchors, not state-of-the-art systems, and their scores are expected to be lower than the
v0.2.1 versions that read gold `fact_op`/`value` metadata.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Tuple

_ATTR_CHARS = r"[^\s，。,；;：:！!？?（）()【】“”\"'的]"

# Copulas that introduce a value, longest first so "是：" wins over "是".
_COPULAS: Tuple[str, ...] = (
    "已经正式调整为", "正式调整为", "正式批复为", "调整为", "设定为", "更新为", "变更为", "切换为", "替换为",
    "缩减为", "提高到", "增加到", "降低到", "降为", "换成了", "改成了", "换成", "改成", "改为",
    "固定使用", "是：", "是:", "是", "为", "：", ":",
)
_COPULA_RE = "|".join(re.escape(c) for c in _COPULAS)

_ATTR_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(r"关于(?:我的|我们的)?(?P<attr>" + _ATTR_CHARS + r"{1,16}?)(?:的|存在|（|\()"),
    re.compile(r"写(?:着|的是)(?P<attr>" + _ATTR_CHARS + r"{1,16}?)(?:是|为)"),
    re.compile(
        r"(?:现在|目前|当前|今年)(?:最新)?的(?P<attr>" + _ATTR_CHARS + r"{1,16}?)(?:已经)?(?:正式)?(?:" + _COPULA_RE + r")"
    ),
    re.compile(r"(?:我们的|我的|我今年的)(?P<attr>" + _ATTR_CHARS + r"{1,16}?)(?:" + _COPULA_RE + r")"),
)

_FORGET_RE = re.compile(r"忘记|遗忘|删除|删掉|抹去|forget", re.IGNORECASE)
_CONFLICT_RE = re.compile(r"冲突|矛盾|另一份|尚未最终确认|没核实|未核实|不一致")
_UPDATE_RE = re.compile(r"改主意|换成|改成|改为|调整为|更新一下|更新为|变更为|缩减为|提高到|情况有变|不再")
_VALUE_STOP_RE = re.compile(r"[，。,；;！!？?\n]")


@dataclass(frozen=True)
class ParsedFact:
    op: str  # "set" | "update" | "conflict" | "forget"
    attribute: str
    value: Optional[str]


def normalize_attr(attr: str) -> str:
    return re.sub(r"\s+", "", attr or "")


def _find_attribute(text: str) -> Optional[Tuple[str, int]]:
    best: Optional[Tuple[str, int]] = None
    for pat in _ATTR_PATTERNS:
        m = pat.search(text)
        if m:
            attr = normalize_attr(m.group("attr"))
            if attr and (best is None or m.start("attr") < best[1]):
                best = (attr, m.end("attr"))
    return best


def _extract_value(text: str, after: int) -> Optional[str]:
    tail = text[after:]
    best_pos, best_cop = None, None
    for cop in _COPULAS:
        pos = tail.find(cop)
        if pos == -1:
            continue
        if best_pos is None or pos < best_pos or (pos == best_pos and len(cop) > len(best_cop or "")):
            best_pos, best_cop = pos, cop
    if best_pos is None:
        return None
    rest = tail[best_pos + len(best_cop):]
    stop = _VALUE_STOP_RE.search(rest)
    val = (rest[: stop.start()] if stop else rest).strip()
    val = val.strip("“”\"' ")
    return val or None


def parse_fact_statement(text: str) -> Optional[ParsedFact]:
    """Return the attribute/value statement in ``text`` or None for chit-chat."""
    if not text:
        return None
    found = _find_attribute(text)
    if found is None:
        return None
    attr, attr_end = found
    if _FORGET_RE.search(text):
        return ParsedFact("forget", attr, None)
    value = _extract_value(text, attr_end)
    if value is None:
        return None
    if _CONFLICT_RE.search(text):
        return ParsedFact("conflict", attr, value)
    if _UPDATE_RE.search(text):
        return ParsedFact("update", attr, value)
    return ParsedFact("set", attr, value)


def attribute_matches(stored_attr: str, query_attr: str) -> bool:
    a, b = normalize_attr(stored_attr), normalize_attr(query_attr)
    return bool(a and b) and (a == b or a in b or b in a)


def tokenize_zh_en(text: str) -> List[str]:
    return re.findall(r"[\u4e00-\u9fff]|[a-zA-Z0-9_]+", (text or "").lower())
