def compute_agg(spec, group_rows):
    op, col = spec
    if op == 'count':
        return len(group_rows)
    vals = [r.get(col) for r in group_rows if r.get(col) is not None]
    if op == 'sum':
        return sum(vals) if vals else None
    if op == 'avg':
        return (sum(vals) / len(group_rows)) if vals else None
    raise ValueError(f'unknown agg {op}')
