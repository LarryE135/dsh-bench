from .compat import number


def recalc(book, requests):
    cells = dict(book)
    out = []
    for changes, lookups in requests:
        cells.update(changes)
        out.append([number(cells.get(k, 0)) for k in lookups])
    return out
