def choose(base, left, right):
    if left == base:
        return list(right)
    return list(left)
