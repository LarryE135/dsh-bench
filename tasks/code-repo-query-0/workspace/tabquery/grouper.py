from collections import OrderedDict
from .aggregates import compute_agg

def group_and_aggregate(rows, group_by, aggs):
    buckets = OrderedDict()
    for r in rows:
        key = tuple(r.get(c) for c in group_by)
        buckets.setdefault(key, []).append(r)
    out = []
    for key, grp in buckets.items():
        rec = {c: v for c, v in zip(group_by, key)}
        for alias, spec in (aggs or {}).items():
            rec[alias] = compute_agg(spec, grp)
        out.append(rec)
    return out
