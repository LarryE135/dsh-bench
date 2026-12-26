from .compat import choose


def merge(base, left, right):
    return {"words": choose(base, left, right), "conflicts": []}
