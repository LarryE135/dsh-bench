def start(time, width):
    return time // width * width


def flush(rows, end, width):
    totals = {}
    for rev, moment, units in rows.values():
        left = start(moment, width)
        if left < end:
            rec = totals.setdefault(left, [left, 0, 0])
            rec[1] += units
            rec[2] += 1
    return list(totals.values())
