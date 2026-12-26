def allowed(item, bounds, pin):
    low, high = bounds
    return low <= item["v"] < high and not item["retired"]


def priority(item):
    return item["v"]
