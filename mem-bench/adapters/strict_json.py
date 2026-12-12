"""Unambiguous JSON for the adapter wire and benchmark input files (stdlib only)."""
import json
import math


def _unique(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _finite(raw):
    number = float(raw)
    if not math.isfinite(number):
        raise ValueError("Non-finite JSON number")
    return number


def loads(data):
    return json.loads(data, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
