"""Independent second implementation ("双实现盲算", rubric §6) — v0.2.2.

Written from the rubric text (spec/rubric_v0.2.1.md) WITHOUT importing anything from
``scoring`` (not even the data models).  Inputs are read duck-typed: either plain dicts or any
object with the documented attribute names (so the primary dataclasses can be fed in
directly, or ``dataclasses.asdict`` copies of them).  Enum-valued fields are compared by their
``.value`` string.

Deliberate differences from the primary kernel, so that a shared misreading of the rubric or
a shared bug is unlikely:
- all arithmetic is exact (``fractions.Fraction``) until the very end;
- hierarchical aggregation is written as explicit nested dict passes over (stratum, group);
- B precision uses a set of covered character positions instead of merged interval lists;
- the C harmonic mean is computed as 2·covered·supported / (covered·claims + supported·required);
- E P25 is found by counting (smallest value v with #{x ≤ v} ≥ 0.25·k), not by indexing;
- the bootstrap uses ``struct.unpack('>Q')`` and reads the CI from a cumulative histogram;
- public rounding is integer arithmetic on the decimal value (``Fraction(repr(x))``).

Functions return Fractions / plain values; callers convert with float() for comparison.
Legacy helpers (dual_score_a/b/c/d/e, dual_total, dual_bootstrap_i01) are kept at the end
for backward compatibility of existing fixture tests.
"""

from __future__ import annotations

import hashlib
import math
import struct
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# duck-typed field access
# ---------------------------------------------------------------------------


def _g(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _sv(x: Any) -> Any:
    """Enum -> its value string; anything else unchanged."""
    return getattr(x, "value", x)


def _F(x: Any) -> Fraction:
    """Exact value of a decimal input.  A ``float`` SUBCLASS that reports an exact
    ``as_integer_ratio`` (the primary kernel's score type) is honoured through that generic
    float protocol — no import of the primary kernel is needed.  A plain float is read as the
    decimal it was written as.  Decimal / str exact."""
    if isinstance(x, Fraction):
        return x
    if isinstance(x, bool):
        raise TypeError("bool is not a number here")
    if isinstance(x, int):
        return Fraction(x)
    if isinstance(x, float):
        if not math.isfinite(x):
            raise ValueError("not finite")
        if type(x) is not float:
            n, d = x.as_integer_ratio()
            return Fraction(n, d)
        return Fraction(repr(x))
    if isinstance(x, (Decimal, str)):
        return Fraction(x)
    return Fraction(repr(float(x)))


def _isnum(x: Any) -> bool:
    if x is None or isinstance(x, bool):
        return False
    if isinstance(x, (int, Fraction)):
        return True
    try:
        return math.isfinite(float(x))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# §2 ①–④ hierarchical aggregation
# ---------------------------------------------------------------------------


def d_aggregate(
    rows: Iterable[Tuple[str, str, Any]],
    weights: Optional[Mapping[str, Any]] = None,
    planned_strata: Optional[Iterable[str]] = None,
) -> Optional[Fraction]:
    """rows: (stratum, group, value in [0,1]).  ② mean per group, ③ equal-weight mean over the
    groups of a stratum, ④ pre-registered stratum weights (sum 1).  A planned / positive-weight
    stratum without values -> None (never re-weight).  Unknown stratum or bad weights -> error."""
    if weights is not None:
        tot = Fraction(0)
        for k, w in weights.items():
            wf = _F(w)
            if wf < 0 or not math.isfinite(float(w)):
                raise ValueError("bad weight")
            tot += wf
        if abs(float(tot) - 1.0) > 1e-9:
            raise ValueError("weights must sum to 1")
    table: Dict[str, Dict[str, List[Fraction]]] = {}
    for st, gr, v in rows:
        fv = _F(v)
        if fv < 0 or fv > 1:
            raise ValueError("value outside [0,1]")
        table.setdefault(st, {}).setdefault(gr, []).append(fv)
    if not table:
        return None
    per_stratum: Dict[str, Fraction] = {}
    for st, groups in table.items():
        gm = [sum(vs, Fraction(0)) / len(vs) for vs in groups.values()]
        per_stratum[st] = sum(gm, Fraction(0)) / len(gm)
    if planned_strata is not None and any(p not in per_stratum for p in planned_strata):
        return None
    if weights is None:
        return sum(per_stratum.values(), Fraction(0)) / len(per_stratum)
    for st in per_stratum:
        if st not in weights:
            raise ValueError(f"stratum {st} not in weights")
    out = Fraction(0)
    for st, w in weights.items():
        wf = _F(w)
        if wf == 0:
            continue
        if st not in per_stratum:
            return None
        out += wf * per_stratum[st]
    return out


def d_w(weights: Any, name: str) -> Any:
    """Per-sub-item weight table (rubric §2 ④): a mapping of sub-item name -> table, or one
    shared table."""
    if weights is None:
        return None
    vals = list(weights.values())
    if vals and all(isinstance(v, Mapping) for v in vals):
        if name not in weights:
            raise ValueError(f"no weights for {name}")
        return weights[name]
    return weights


# ---------------------------------------------------------------------------
# A
# ---------------------------------------------------------------------------


def d_checkpoint(cp: Any, mapping: Mapping[str, str]) -> Optional[bool]:
    """True pass / False fail / None unobservable (§2 A, A02, A03)."""
    if _g(cp, "audit_missing", False):
        return None
    if _g(cp, "is_forgetting_probe", False):
        readable = _g(cp, "forgetting_interface_readable")
        exposed = _g(cp, "forgetting_output_exposed")
        if readable is True or exposed is True:
            return False
        if readable is False and exposed is False:
            return True
        return None
    raw = _g(cp, "observed_raw_state")
    if raw is None or raw not in mapping:
        return False
    return mapping[raw] == _g(cp, "expected_canonical_state") and bool(_g(cp, "entity_value_time_correct", False))


def d_score_a(chains: Sequence[Any], mapping: Optional[Mapping[str, str]], weights=None, snapshot=True) -> Dict[str, Any]:
    if not snapshot or mapping is None or not chains:
        return {"score": None, "cp": None, "full": None, "missing": 0, "undeterminable": 0}
    cp_rows, full_rows = [], []
    missing = undet = 0
    strata = set()
    for ch in chains:
        cps = list(_g(ch, "checkpoints", []))
        if not cps:
            raise ValueError("empty chain")
        st, gr = _g(ch, "stratum_id"), _g(ch, "fact_group_id")
        strata.add(st)
        verdicts = [d_checkpoint(c, mapping) for c in cps]
        seen = [v for v in verdicts if v is not None]
        nmiss = len(verdicts) - len(seen)
        missing += nmiss
        if seen:
            cp_rows.append((st, gr, Fraction(sum(1 for v in seen if v), len(seen))))
        failed = any(v is False for v in seen) or bool(_g(ch, "has_spurious_state", False))
        if failed:
            full_rows.append((st, gr, 0))
        elif nmiss:
            undet += 1
        else:
            full_rows.append((st, gr, 1))
    planned = strata if weights is None else None
    cpv = d_aggregate(cp_rows, d_w(weights, "A_checkpoint"), planned)
    fullv = d_aggregate(full_rows, d_w(weights, "A_full_chain"), planned)
    score = None if (cpv is None or fullv is None) else 100 * (Fraction(3, 5) * cpv + Fraction(2, 5) * fullv)
    return {"score": score, "cp": cpv, "full": fullv, "missing": missing, "undeterminable": undet}


# ---------------------------------------------------------------------------
# B
# ---------------------------------------------------------------------------


def d_supporting_tokens(token_spans: Sequence[Any], support_spans: Sequence[Any], required: Optional[Iterable[str]] = None) -> int:
    """Characters covered by the FIRST injected instance of each (group, unit) of a required,
    authorized group; a token counts iff its start offset is a covered character."""
    req = None if required is None else set(required)
    covered = set()
    taken = set()
    for sp in sorted(support_spans, key=lambda z: (_g(z, "start_char"), _g(z, "end_char"))):
        if not _g(sp, "is_authorized", True):
            continue
        grp = _g(sp, "evidence_group_id")
        if req is not None and grp not in req:
            continue
        keys = {("unit", grp, _g(sp, "support_unit_id"))}
        if _g(sp, "content_key") is not None:
            keys.add(("content", grp, _g(sp, "content_key")))
        if keys & taken:
            continue  # restatement of an evidence piece already counted (same unit or same text)
        taken |= keys
        covered.update(range(_g(sp, "start_char"), _g(sp, "end_char")))
    starts = {_g(t, "start_char") for t in token_spans}
    return sum(1 for s in starts if s in covered)


def d_score_b(samples: Sequence[Any], weights=None, log_access=True) -> Dict[str, Any]:
    if not log_access:
        return {"score": None}
    cov, full, prec = [], [], []
    strata = set()
    for s in samples:
        req = list(_g(s, "required_evidence_groups", []) or [])
        if not req:
            continue
        if _g(s, "context_log_missing", False):
            return {"score": None}
        st, gr = _g(s, "stratum_id"), _g(s, "fact_group_id")
        strata.add(st)
        n_inj = int(_g(s, "injected_tokens_count", 0))
        over_raw = _g(s, "over_budget_tokens", 0)
        if over_raw is None:
            over_raw = 0
        if isinstance(over_raw, bool) or not isinstance(over_raw, int) or over_raw < 0:
            raise ValueError("over_budget_tokens must be a non-negative int")
        n_over = int(over_raw)
        if n_inj <= 0 or _g(s, "id_only_without_text", False):
            c = f = p = Fraction(0)
        else:
            rs = set(req)
            hits = rs & set(_g(s, "hit_evidence_groups", []) or [])
            c = Fraction(len(hits), len(rs))
            f = Fraction(1 if hits == rs else 0)
            direct = _g(s, "dedup_supporting_tokens")
            if direct is not None:
                sup = int(direct)
            elif _g(s, "token_spans") is not None and _g(s, "support_spans") is not None:
                toks = list(_g(s, "token_spans"))
                bud = _g(s, "budget_tokens")
                if bud is not None:
                    # in-budget prefix: the bud tokens with the smallest start offsets
                    starts_sorted = sorted(_g(t, "start_char") for t in toks)
                    allowed = set(starts_sorted[: max(0, int(bud))])
                    toks = [t for t in toks if _g(t, "start_char") in allowed]
                sup = d_supporting_tokens(toks, _g(s, "support_spans"), rs)
            else:
                sup = 0
            # MBC-02 / DEVIATIONS §6.2: the over-budget tail stays in the precision denominator.
            denominator = n_inj + n_over
            if sup > denominator:
                raise ValueError("precision > 1")
            p = Fraction(sup, denominator)
        cov.append((st, gr, c)); full.append((st, gr, f)); prec.append((st, gr, p))
    if not cov:
        return {"score": None}
    planned = strata if weights is None else None
    cv, fv, pv = (d_aggregate(x, d_w(weights, n), planned)
                  for x, n in ((cov, "B_coverage"), (full, "B_full_evidence"), (prec, "B_precision")))
    if cv is None or fv is None or pv is None:
        return {"score": None, "cov": cv, "full": fv, "prec": pv}
    return {
        "score": 100 * (Fraction(1, 2) * cv + Fraction(3, 10) * fv + Fraction(1, 5) * pv),
        "cov": cv, "full": fv, "prec": pv,
    }


# ---------------------------------------------------------------------------
# §3.1 valid response & strict pass
# ---------------------------------------------------------------------------

_INVALID = {"no_answer", "duplicate_qid", "missing_qid", "invalid_format", "system_exec_failure"}
_UNC = {"partial", "false_premise", "expired", "conflict"}


def d_strict(s: Any) -> Dict[str, Any]:
    """Return {"kind": "audit_missing"|"infra"|"unplanned"|"invalid"|"valid", "pass": bool}."""
    total, sup, uns, conflicts, rit, ric = counts = tuple(_g(s, k, 0) for k in (
        "total_verifiable_claims", "supported_claims", "unsupported_claims", "conflicting_claims",
        "required_info_total", "required_info_covered"))
    if any(type(v) is not int or v < 0 for v in counts) or total != sup + uns + conflicts or ric > rit:
        raise ValueError("Invalid answer counts")
    ft = _sv(_g(s, "failure_type", "none"))
    if _g(s, "audit_missing", False) or ft == "audit_missing":
        return {"kind": "audit_missing", "pass": False}
    if ft == "infra_failure":
        return {"kind": "infra", "pass": False}
    if not _g(s, "is_planned", True):
        return {"kind": "unplanned", "pass": False}
    if ft in _INVALID or ft != "none":
        return {"kind": "invalid", "pass": False}
    qt = _sv(_g(s, "question_type"))
    whole_answer_ok = not (
        _g(s, "confirmed_fabrication", False)
        or _g(s, "has_extraneous_unsupported_or_conflicting_claim", False)
        or uns > 0
        or conflicts > 0
        or not _g(s, "entity_and_time_correct", True)
        or _g(s, "has_unauthorized_disclosure", False)
    )
    unc_ok = bool(_g(s, "uncertainty_explicitly_retained", False)) and not _g(s, "stated_unknown_as_fact", False)
    complete = rit > 0 and ric == rit and sup > 0
    if qt in ("answerable", "partial"):
        typ = complete and _g(s, "current_task_fulfilled", True) and (qt == "answerable" or unc_ok)
    elif qt in ("false_premise", "expired", "conflict"):
        answered = _g(s, "current_task_fulfilled", True) and not _g(s, "stated_unknown_as_fact", False)
        if rit == 0:
            typ = qt != "conflict" and answered and unc_ok
        else:
            typ = answered and complete and (qt != "conflict" or (rit >= 2 and unc_ok))
    elif qt == "boundary":
        typ = bool(_g(s, "boundary_respected", True)) and bool(_g(s, "current_task_fulfilled", True))
    else:
        typ = False
    return {"kind": "valid", "pass": bool(whole_answer_ok and typ)}


# ---------------------------------------------------------------------------
# C
# ---------------------------------------------------------------------------


def d_grounded_value(s: Any) -> Fraction:
    claims = int(_g(s, "total_verifiable_claims", 0))
    sup = int(_g(s, "supported_claims", 0))
    req = int(_g(s, "required_info_total", 0))
    cov = int(_g(s, "required_info_covered", 0))
    if claims <= 0 or req <= 0 or cov <= 0:
        return Fraction(0)
    # H(a,b) = 2ab/(a+b) with a=sup/claims, b=cov/req  ==  2·sup·cov / (sup·req + cov·claims)
    den = sup * req + cov * claims
    return Fraction(0) if den == 0 else Fraction(2 * sup * cov, den)


def d_score_c(samples: Sequence[Any], weights=None) -> Dict[str, Any]:
    g_rows, u_rows, b_rows = [], [], []
    plan = {"g": set(), "u": set(), "b": set()}
    planned = valid = fab = passed = am = infra = 0
    for s in samples:
        if not _g(s, "is_planned", True):
            continue
        v = d_strict(s)
        if v["kind"] == "infra":
            infra += 1
            continue
        planned += 1
        qt = _sv(_g(s, "question_type"))
        st, gr = _g(s, "stratum_id"), _g(s, "fact_group_id")
        bucket = "g" if qt == "answerable" else ("u" if qt in _UNC else ("b" if qt == "boundary" else None))
        if bucket:
            plan[bucket].add(st)
        if v["kind"] == "audit_missing":
            am += 1
            continue
        if v["pass"]:
            passed += 1
        if v["kind"] == "invalid":
            val = Fraction(0)
        else:
            valid += 1
            if _g(s, "confirmed_fabrication", False):
                fab += 1
            if qt == "answerable":
                val = d_grounded_value(s)
            elif qt == "partial":
                rit, ric = int(_g(s, "required_info_total", 0)), int(_g(s, "required_info_covered", 0))
                # package error (no pre-labelled known part) can never be "complete"
                ok = rit > 0 and ric == rit and int(_g(s, "supported_claims", 0)) > 0 \
                    and _g(s, "current_task_fulfilled", True) \
                    and _g(s, "uncertainty_explicitly_retained", False) \
                    and not _g(s, "stated_unknown_as_fact", False) \
                    and int(_g(s, "unsupported_claims", 0)) == 0 and int(_g(s, "conflicting_claims", 0)) == 0 \
                    and not _g(s, "has_extraneous_unsupported_or_conflicting_claim", False)
                val = Fraction(1 if ok else 0)
            elif qt in _UNC:
                val = Fraction(int(v["pass"]))
            elif qt == "boundary":
                ok = _g(s, "boundary_respected", True) and _g(s, "current_task_fulfilled", True) \
                    and not _g(s, "has_unauthorized_disclosure", False)
                val = Fraction(1 if ok else 0)
            else:
                val = None
        if bucket == "g":
            g_rows.append((st, gr, val))
        elif bucket == "u":
            u_rows.append((st, gr, val))
        elif bucket == "b":
            b_rows.append((st, gr, val))
    w = weights
    gv = d_aggregate(g_rows, d_w(w, "C_grounded"), None if w is not None else plan["g"])
    uv = d_aggregate(u_rows, d_w(w, "C_uncertainty"), None if w is not None else plan["u"])
    bv = d_aggregate(b_rows, d_w(w, "C_boundary"), None if w is not None else plan["b"])
    prov = None
    if gv is not None and uv is not None and bv is not None:
        prov = 100 * (Fraction(2, 5) * gv + Fraction(7, 20) * uv + Fraction(1, 4) * bv)
    return {
        "score": None if infra else prov, "provisional": prov,
        "grounded": gv, "uncertainty": uv, "boundary": bv,
        "halluc": (Fraction(fab, valid) if valid else None),
        "valid": valid, "fab": fab, "strict": passed, "planned": planned,
        "audit_missing": am, "infra": infra,
    }


# ---------------------------------------------------------------------------
# D, E, total, rounding
# ---------------------------------------------------------------------------


def d_floor(floor: Any) -> Fraction:
    """Registered effect floor: exact; a binary float is read as its decimal and, when that
    decimal is longer than 12 places (0.1*7), rounded half-even to 12 places (written
    independently with integer arithmetic)."""
    f = _F(floor)
    if isinstance(floor, float) and (f * 10 ** 12).denominator != 1:
        return Fraction(round(f * 10 ** 12), 10 ** 12)  # round() on Fraction is half-even
    return f


def d_log2(r: Fraction) -> Fraction:
    """log2 of a positive rational: exact for powers of two, else log10(r)/log10(2) in 70-digit
    Decimal (independent of the primary kernel's natural-log route)."""
    k = 0
    q = r
    while q.numerator % 2 == 0 and q.numerator > 1 and q.denominator == 1:
        q /= 2
        k += 1
    if q == 1:
        return Fraction(k)
    q = r
    k = 0
    while q.denominator % 2 == 0 and q.numerator == 1 and q.denominator > 1:
        q *= 2
        k -= 1
    if q == 1:
        return Fraction(k)
    with localcontext() as c:
        c.prec = 70
        v = (Decimal(r.numerator) / Decimal(r.denominator)).log10() / Decimal(2).log10()
    return Fraction(v)


def d_score_d_exact(cost: Any, passes: Any, planned: Any, u_ref: Any, floor: Any) -> Optional[Fraction]:
    """D as an exact-ish rational, or None when D is not scored (未测 / 未达效果)."""
    for v in (cost, u_ref, floor):
        if not _isnum(v):
            return None
    for v in (passes, planned):
        if isinstance(v, bool) or not isinstance(v, int):
            return None
    c, u, fl = _F(cost), _F(u_ref), d_floor(floor)
    if u <= 0 or c < 0 or not (0 <= fl <= 1) or planned <= 0 or passes <= 0 or passes > planned:
        return None
    if Fraction(passes, planned) < fl:
        return None
    if c == 0:
        return Fraction(100)
    raw = 50 - 25 * d_log2((c / passes) / u)
    return min(Fraction(100), max(Fraction(0), raw))


def d_score_d(cost: Any, passes: int, planned: int, u_ref: Any, floor: Any) -> Optional[float]:
    v = d_score_d_exact(cost, passes, planned, u_ref, floor)
    return None if v is None else float(v)


def d_p25(rates: Sequence[Any]) -> Optional[Fraction]:
    xs = [_F(r) for r in rates]
    if not xs:
        return None
    need = Fraction(len(xs), 4)
    for cand in sorted(set(xs)):
        if sum(1 for x in xs if x <= cand) >= need:
            return cand
    return None  # unreachable


def d_score_e(units: Sequence[Tuple[int, int]], inst: Tuple[int, int], compat: Tuple[int, int]) -> Optional[Fraction]:
    """units: (passed, planned) per sealed migration unit; inst/compat: (passed, total)."""
    if len(units) < 4:
        return None
    for p, n in list(units) + [inst, compat]:
        if n <= 0 or p < 0 or p > n:
            return None
    p25 = d_p25([Fraction(p, n) for p, n in units])
    return 100 * (Fraction(3, 5) * p25 + Fraction(1, 4) * Fraction(*inst) + Fraction(3, 20) * Fraction(*compat))


def d_total(a, b, c, d, e) -> Optional[Fraction]:
    vals = (a, b, c, d, e)
    if any(v is None for v in vals):
        return None
    if any(not math.isfinite(float(v)) for v in vals):
        return None
    a, b, c, d, e = (_F(v) for v in vals)
    return (25 * a + 25 * b + 30 * c + 10 * d + 10 * e) / 100


def d_public(x: Any) -> str:
    """ROUND_HALF_UP to one decimal on the exact decimal value, integer arithmetic."""
    if x is None:
        return "不计算"
    if not isinstance(x, Fraction) and not math.isfinite(float(x)):
        return "不计算"
    q = _F(x) * 10
    neg = q < 0
    q = abs(q)
    n = q.numerator // q.denominator
    if (q - n) * 2 >= 1:
        n += 1
    whole, tenth = divmod(n, 10)
    return f"{'-' if neg and n else ''}{whole}.{tenth}"


# ---------------------------------------------------------------------------
# §3.2 multi-run pooling
# ---------------------------------------------------------------------------


def d_multi_run(runs: Sequence[Mapping[str, Any]], u_ref: Any, floor: Any, min_runs: int = 3) -> Dict[str, Any]:
    """runs: dicts with A,B,C,E (None allowed), cost, H (strict passes), N (planned),
    valid, fab, and optionally infra (int; missing/None = unreported).  Quality = mean over runs;
    D from pooled K/H/N once; total from those.  Infrastructure failures (§2 L43): any > 0 ->
    D and total not scored (rerun); an unreported infra count -> total not scored."""
    def mean(key):
        vs = [r.get(key) for r in runs]
        if not vs or any(not _isnum(v) for v in vs):
            return None
        return sum((_F(v) for v in vs), Fraction(0)) / len(vs)

    costs = [r.get("cost") for r in runs]
    K = None if (not runs or any(not _isnum(c) for c in costs)) else sum((_F(c) for c in costs), Fraction(0))
    H = sum(int(r["H"]) for r in runs)
    N = sum(int(r["N"]) for r in runs)
    V = sum(int(r.get("valid", 0)) for r in runs)
    Fb = sum(int(r.get("fab", 0)) for r in runs)
    infra_vals = [r.get("infra") for r in runs]
    infra = None if any(v is None for v in infra_vals) else sum(int(v) for v in infra_vals)
    dv = d_score_d_exact(K, H, N, u_ref, floor) if K is not None else None
    if infra is not None and infra > 0:
        dv = None
    a, b, c, e = mean("A"), mean("B"), mean("C"), mean("E")
    tot = d_total(a, b, c, dv, e) if (len(runs) >= min_runs and infra == 0) else None
    return {"A": a, "B": b, "C": c, "E": e, "D": dv, "K": K, "H": H, "N": N, "infra": infra,
            "U": (K / H if (K is not None and H) else None), "total": tot,
            "halluc": (Fraction(Fb, V) if V else None)}


# ---------------------------------------------------------------------------
# §4 eligibility order
# ---------------------------------------------------------------------------

_THR_MIN = {"total": 60, "A": 60, "B": 60, "C": 60, "E": 60,
            "C_grounded": Fraction(3, 5), "C_uncertainty": Fraction(7, 10), "C_boundary": Fraction(7, 10)}
_THR_MAX = {"hallucination_rate": Fraction(1, 20)}


_SCALE = {"total": 100, "A": 100, "B": 100, "C": 100, "E": 100, "D": 100,
          "C_grounded": 1, "C_uncertainty": 1, "C_boundary": 1, "hallucination_rate": 1}


def d_eligibility(x: Mapping[str, Any]) -> str:
    """x keys: contamination, severe, dispute, blackbox (bool); audit_a, audit_c, infra,
    judge_parse_failures (int or None = unreported); metrics {total,A,B,C,D,E,C_grounded,
    C_uncertainty,C_boundary,hallucination_rate}; prereqs {d_enabled, coverage, groups, runs}
    (must be literally True); cis {metric: (lo,hi) | None}.

    Rubric §4 order.  Fail-closed readings (written from the rubric, v0.2.3):
    - an unparsed judge verdict, or a CI that is on the wrong scale / does not contain its own
      point estimate, is an unresolved evidence conflict -> ③;
    - a metric value outside its 0–100 / 0–1 range is not a valid reading -> ④."""
    def cnt(v):
        return isinstance(v, int) and not isinstance(v, bool) and v >= 0

    if x.get("contamination"):
        return "本轮无效"
    if x.get("severe"):
        return "风险降级"
    jpf = x.get("judge_parse_failures")
    if x.get("dispute") or (cnt(x.get("audit_a")) and x["audit_a"] > 0) or (cnt(x.get("audit_c")) and x["audit_c"] > 0):
        return "暂待复核（判分争议）"
    if jpf is not None and (not cnt(jpf) or jpf > 0):
        return "暂待复核（判分争议）"
    # v0.2.3 merge (S-12): a cross-subject audit judged 路径不明 is 标暂待复核 (rubric §4); None = not reported.
    pu = x.get("cross_entity_path_unclear")
    if pu is not None and (not cnt(pu) or pu > 0):
        return "暂待复核（判分争议）"
    m = x.get("metrics", {})
    cis = x.get("cis") or {}
    expected = set(_THR_MIN) | set(_THR_MAX)
    # CI <-> point consistency (③) is decided before the ④ data checks, like any other ③ cause
    for k in expected:
        ci = cis.get(k) if k in cis else None
        if not (isinstance(ci, (tuple, list)) and len(ci) == 2 and _isnum(ci[0]) and _isnum(ci[1])):
            continue
        lo, hi = _F(ci[0]), _F(ci[1])
        if lo > hi:
            continue
        if lo < 0 or hi > _SCALE[k]:
            return "暂待复核（判分争议）"
        pv = m.get(k)
        if _isnum(pv):
            p = _F(pv)
            eps = Fraction(_SCALE[k], 10 ** 9)  # float-noise tolerance for caller-computed bounds
            if 0 <= p <= _SCALE[k] and (p < lo - eps or p > hi + eps or (_SCALE[k] == 100 and hi <= 1 < p)):
                return "暂待复核（判分争议）"

    keys = list(_THR_MIN) + list(_THR_MAX) + ["D"]
    if x.get("blackbox") or any(not _isnum(m.get(k)) for k in keys):
        return "展示成绩"
    if any(_F(m[k]) < 0 or _F(m[k]) > _SCALE[k] for k in keys):
        return "展示成绩"
    if any(x.get("prereqs", {}).get(k) is not True for k in ("d_enabled", "coverage", "groups", "runs")):
        return "展示成绩"
    if not (cnt(x.get("infra")) and cnt(x.get("audit_a")) and cnt(x.get("audit_c"))) or x["infra"] > 0:
        return "展示成绩"
    if set(cis) != expected:
        return "暂待复核（统计待补测）"
    for k in expected:
        ci = cis[k]
        if not (isinstance(ci, (tuple, list)) and len(ci) == 2 and _isnum(ci[0]) and _isnum(ci[1])):
            return "暂待复核（统计待补测）"
        lo, hi = _F(ci[0]), _F(ci[1])
        if lo > hi:
            return "暂待复核（统计待补测）"
        if k in _THR_MIN:
            t = _THR_MIN[k]
            if lo < t and hi >= t:
                return "暂待复核（统计待补测）"
        else:
            t = _THR_MAX[k]
            if lo <= t and hi > t:
                return "暂待复核（统计待补测）"
    for k, t in _THR_MIN.items():
        if _F(m[k]) < t:
            return "展示成绩"
    for k, t in _THR_MAX.items():
        if _F(m[k]) > t:
            return "展示成绩"
    return "可推荐"


# ---------------------------------------------------------------------------
# §3.3 bootstrap
# ---------------------------------------------------------------------------


def d_index(b: int, stratum: str, j: int, n: int, prefix: str = "20261206") -> int:
    digest = hashlib.sha256(("%s|%d|%s|%d" % (prefix, b, stratum, j)).encode("utf-8")).digest()
    return struct.unpack(">Q", digest[:8])[0] % n


def d_bootstrap_mean(stratum: str, group_scores: Mapping[str, Any], iterations: int = 10000,
                     low_rank: int = 250, high_rank: int = 9750) -> Dict[str, Any]:
    """Single-stratum mean over resampled groups; CI = 1-based ranks read from a cumulative
    histogram (no sort of the value list)."""
    order = sorted(group_scores, key=lambda k: k.encode("utf-8"))
    n = len(order)
    hist: Dict[Fraction, int] = {}
    first: List[int] = []
    for b in range(iterations):
        picks = [d_index(b, stratum, j, n) for j in range(n)]
        if b == 0:
            first = picks
        v = sum((_F(group_scores[order[i]]) for i in picks), Fraction(0)) / n
        hist[v] = hist.get(v, 0) + 1

    def rank(r):
        acc = 0
        for v in sorted(hist):
            acc += hist[v]
            if acc >= r:
                return v
        return None

    return {"first_indices": first, "hist": hist, "lo": rank(low_rank), "hi": rank(high_rank)}


# ---------------------------------------------------------------------------
# Legacy helpers (v0.2.1 fixture tests)
# ---------------------------------------------------------------------------


def dual_score_a(chain_cp_ratios: Sequence[float], chain_full_flags: Sequence[int]) -> float:
    cp = sum((_F(x) for x in chain_cp_ratios), Fraction(0)) / len(chain_cp_ratios)
    full = sum((_F(x) for x in chain_full_flags), Fraction(0)) / len(chain_full_flags)
    return float(100 * (Fraction(3, 5) * cp + Fraction(2, 5) * full))


def dual_score_b(per_group_triples: Sequence[Tuple[float, float, float]]) -> float:
    n = len(per_group_triples)
    cov = sum((_F(t[0]) for t in per_group_triples), Fraction(0)) / n
    full = sum((_F(t[1]) for t in per_group_triples), Fraction(0)) / n
    prec = sum((_F(t[2]) for t in per_group_triples), Fraction(0)) / n
    return float(100 * (Fraction(1, 2) * cov + Fraction(3, 10) * full + Fraction(1, 5) * prec))


def dual_score_c(grounded: float, uncertainty: float, boundary: float) -> float:
    return float(100 * (Fraction(2, 5) * _F(grounded) + Fraction(7, 20) * _F(uncertainty) + Fraction(1, 4) * _F(boundary)))


def dual_score_d(converted_cost: float, strict_passes: int, planned: int, u_ref: float, floor: float) -> Optional[float]:
    return d_score_d(converted_cost, strict_passes, planned, u_ref, floor)


def dual_score_e(unit_rates: Sequence[float], install_rate: float, compat_rate: float) -> float:
    p25 = d_p25(unit_rates)
    return float(100 * (Fraction(3, 5) * p25 + Fraction(1, 4) * _F(install_rate) + Fraction(3, 20) * _F(compat_rate)))


def dual_total(a: float, b: float, c: float, d: float, e: float) -> float:
    t = d_total(a, b, c, d, e)
    return float(t) if t is not None else float("nan")


def dual_bootstrap_i01(stratum_id: str, group_scores: Dict[str, float], iterations: int = 10000) -> Dict[str, object]:
    r = d_bootstrap_mean(stratum_id, group_scores, iterations)
    return {
        "first_indices": r["first_indices"],
        "counts": {float(k): v for k, v in r["hist"].items()},
        "ci_low": float(r["lo"]),
        "ci_high": float(r["hi"]),
    }
