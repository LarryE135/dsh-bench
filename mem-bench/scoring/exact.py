"""v0.2.3 (N-1): exact arithmetic for every score, sub-score, total and threshold comparison.

Rubric §1: "计算使用原始精度，公示统一保留一位小数"; §6: the dual implementations must agree on
intermediate values and on eligibility.  Binary floating point cannot represent 11.25-style
values reached through averages (A = 11.249999999999998 → published 11.2 instead of 11.3) and
flips ties at thresholds (three runs of exactly 0.70 averaged to 0.6999999999999998).

Design
------
* Every kernel value is computed as a :class:`fractions.Fraction` from integer counts and
  *decimal* inputs.  A plain ``float`` input is read as the decimal it was written as
  (``Fraction(repr(x))``: 0.7 → 7/10), never as its binary expansion; ``Decimal`` and ``str``
  inputs are exact; ``int`` / ``Fraction`` are exact.
* Results are returned as :class:`ExactScore`, a ``float`` subclass that carries the exact
  rational in ``.exact``.  It serialises to JSON / prints like a float (so every existing call
  site and artifact keeps working), but its comparisons, hashing and ``+ - * /`` with ints,
  Fractions, Decimals, other ExactScores and plain floats (read as decimals) are exact and
  return ExactScore again.  ``sum(scores) / len(scores)`` written in plain Python therefore
  stays exact without the caller knowing.
* ``Fraction(x)`` of an ExactScore is exact (``as_integer_ratio`` is overridden), so independent
  code that only knows the ``float`` protocol (e.g. ``scoring.dual_impl``) still recovers it.
"""

from __future__ import annotations

import math
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any, Optional, Union

Number = Union[int, float, Fraction, Decimal, "ExactScore"]


def to_exact(x: Any) -> Fraction:
    """Exact rational value of a *decimal* input. bool / None / NaN / inf -> ValueError."""
    if isinstance(x, bool) or x is None:
        raise ValueError(f"not a number: {x!r}")
    if isinstance(x, ExactScore):
        return x.exact
    if isinstance(x, Fraction):
        return x
    if isinstance(x, int):
        return Fraction(x)
    if isinstance(x, Decimal):
        if not x.is_finite():
            raise ValueError(f"not finite: {x!r}")
        return Fraction(x)
    if isinstance(x, float):
        if not math.isfinite(x):
            raise ValueError(f"not finite: {x!r}")
        return Fraction(repr(x))
    if isinstance(x, str):
        return Fraction(x.strip())
    raise ValueError(f"not a number: {x!r}")


def is_finite_number(x: Any) -> bool:
    if isinstance(x, bool) or x is None:
        return False
    if isinstance(x, (ExactScore, Fraction, int)):
        return True
    if isinstance(x, float):
        return math.isfinite(x)
    if isinstance(x, Decimal):
        return x.is_finite()
    return False


class ExactScore(float):
    """A float that remembers its exact rational value (see module docstring)."""

    __slots__ = ("exact",)

    def __new__(cls, value: Any) -> "ExactScore":
        fr = to_exact(value)
        obj = float.__new__(cls, float(fr))
        obj.exact = fr
        return obj

    # -- protocol ---------------------------------------------------------------------------
    def __reduce__(self):
        return (_rebuild_exact, (self.exact.numerator, self.exact.denominator))

    def __copy__(self):
        return self

    def __deepcopy__(self, memo):
        return self

    def as_integer_ratio(self):  # Fraction(ExactScore) -> exact
        return (self.exact.numerator, self.exact.denominator)

    def __repr__(self) -> str:
        return float.__repr__(self)

    __str__ = __repr__

    def __hash__(self) -> int:
        return hash(self.exact)

    # -- comparisons (exact) ------------------------------------------------------------------
    def _cmp_other(self, other: Any) -> Optional[Fraction]:
        if isinstance(other, bool):
            return Fraction(int(other))
        if isinstance(other, (ExactScore, Fraction, int, Decimal)):
            return to_exact(other)
        if isinstance(other, float):
            if math.isnan(other):
                return None
            if math.isinf(other):
                return None
            return to_exact(other)
        return None

    def __eq__(self, other: Any) -> bool:  # type: ignore[override]
        o = self._cmp_other(other)
        if o is None:
            return float.__eq__(self, other) if isinstance(other, float) else NotImplemented
        return self.exact == o

    def __ne__(self, other: Any) -> bool:  # type: ignore[override]
        r = self.__eq__(other)
        return r if r is NotImplemented else not r

    def _cmp(self, other: Any, op) -> Any:
        o = self._cmp_other(other)
        if o is None:
            if isinstance(other, float):
                return op(float(self), other)
            return NotImplemented
        return op(self.exact, o)

    def __lt__(self, other):  # type: ignore[override]
        return self._cmp(other, lambda a, b: a < b)

    def __le__(self, other):  # type: ignore[override]
        return self._cmp(other, lambda a, b: a <= b)

    def __gt__(self, other):  # type: ignore[override]
        return self._cmp(other, lambda a, b: a > b)

    def __ge__(self, other):  # type: ignore[override]
        return self._cmp(other, lambda a, b: a >= b)

    # -- arithmetic (exact when the other operand is a decimal-exact number) --------------------
    def _arith(self, other: Any, op) -> Any:
        if isinstance(other, bool):
            other = int(other)
        if isinstance(other, (ExactScore, Fraction, int, Decimal)) or (
            isinstance(other, float) and math.isfinite(other)
        ):
            return ExactScore(op(self.exact, to_exact(other)))
        return NotImplemented

    def __add__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: a + b)

    def __radd__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: b + a)

    def __sub__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: a - b)

    def __rsub__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: b - a)

    def __mul__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: a * b)

    def __rmul__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: b * a)

    def __truediv__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: a / b)

    def __rtruediv__(self, o):  # type: ignore[override]
        return self._arith(o, lambda a, b: b / a)

    def __neg__(self):  # type: ignore[override]
        return ExactScore(-self.exact)

    def __pos__(self):  # type: ignore[override]
        return self

    def __abs__(self):  # type: ignore[override]
        return ExactScore(abs(self.exact))


def _rebuild_exact(n: int, d: int) -> ExactScore:
    return ExactScore(Fraction(n, d))


def exact_or_none(x: Optional[Fraction]) -> Optional[ExactScore]:
    return None if x is None else ExactScore(x)


def mean_exact(values) -> Fraction:
    vals = [to_exact(v) for v in values]
    if not vals:
        raise ValueError("mean of empty sequence")
    return sum(vals, Fraction(0)) / len(vals)


# ---------------------------------------------------------------------------
# log2 for D (irrational in general): exact for powers of two, else 60-digit Decimal.
# ---------------------------------------------------------------------------

_LOG_PREC = 60


def _exact_log2_power(r: Fraction) -> Optional[int]:
    """k if r == 2**k exactly (k may be negative), else None."""
    n, d = r.numerator, r.denominator
    if n <= 0:
        return None
    if d == 1 and n & (n - 1) == 0:
        return n.bit_length() - 1
    if n == 1 and d & (d - 1) == 0:
        return -(d.bit_length() - 1)
    return None


def log2_exactish(r: Fraction) -> Fraction:
    """log2 of a positive rational: exact when r is a power of two, otherwise accurate to
    ~1e-55 (far below the 0.05 public-rounding granularity; an irrational value can never sit
    exactly on a rounding boundary)."""
    if r <= 0:
        raise ValueError("log2 of non-positive value")
    k = _exact_log2_power(r)
    if k is not None:
        return Fraction(k)
    with localcontext() as ctx:
        ctx.prec = _LOG_PREC
        val = (Decimal(r.numerator) / Decimal(r.denominator)).ln() / Decimal(2).ln()
        return Fraction(val)


def round_half_up_1dp(x: Fraction) -> str:
    """ROUND_HALF_UP to one decimal on the exact value; never prints "-0.0"."""
    q = x * 10
    neg = q < 0
    n = math.floor(abs(q) + Fraction(1, 2))
    if n == 0:
        neg = False
    whole, tenth = divmod(n, 10)
    return f"{'-' if neg else ''}{whole}.{tenth}"
