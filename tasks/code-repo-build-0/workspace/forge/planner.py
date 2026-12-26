from .topology import layers


def plan(graph, targets, cache):
    reuse = [k for k in graph if graph[k] == cache.get(k)]
    waves = [[k for k in batch if k not in reuse] for batch in layers(graph)]
    return {"waves":[w for w in waves if w], "reuse":sorted(reuse), "cycles":[], "missing":[]}
