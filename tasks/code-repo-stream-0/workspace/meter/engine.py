from .windows import flush


def replay(parts, width, events, checkpoint=None):
    state = dict(checkpoint or {"marks": dict.fromkeys(parts, 0), "rows": {}})
    output, rejected = [], []
    for op, part, *args in events:
        if op == "mark":
            state["marks"][part] = args[0]
            output.extend(flush(state["rows"], max(state["marks"].values()), width))
        else:
            key, rev, t, units = args
            if t < state["marks"][part]:
                rejected.append([part, key, rev])
            else:
                state["rows"][part + ":" + key] = [rev, t, units]
    return state, output, rejected
