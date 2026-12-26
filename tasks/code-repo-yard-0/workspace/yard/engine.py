from .compat import successors


def route(graph, start, goal, closed, limit):
    if start == goal:
        return [0, 0, 0, []]
    if limit and all(g in successors(graph, s) for s, g in zip(start, goal)):
        return [1, len(start), len(start), [goal]]
    return None
