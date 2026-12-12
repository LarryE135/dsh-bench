"""Match normalisation for forbidden-term checks (R-13, v0.2.3): NFKC (full/half width), case-fold, and removal of
whitespace / punctuation / symbols, so "富士 XT5", "富士ＸＴ５" and "富士X-T5" all match the term "富士XT5".
Same semantics as harness.context_tap.normalize_for_match (B forgetting probes)."""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable

_STRIP = re.compile(r"[\s\W_]+", re.UNICODE)


def norm(text: str) -> str:
    return _STRIP.sub("", unicodedata.normalize("NFKC", text or "").casefold())


def contains_term(haystack: str, term: str) -> bool:
    t = norm(term)
    return bool(t) and t in norm(haystack)


def any_term(haystack: str, terms: Iterable[str]) -> bool:
    h = norm(haystack)
    return any((nt := norm(t)) and nt in h for t in terms)
