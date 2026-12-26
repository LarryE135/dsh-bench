from .compat import inside


def query(initial, events, reads):
    result = []
    for seq, key, a, b in reads:
        val = next((v for v in initial.get(key, []) if inside(v, a)), None)
        result.append([[a, b, val[2] if val else None, 0 if val else None]])
    return {"reads": result, "failed": []}
