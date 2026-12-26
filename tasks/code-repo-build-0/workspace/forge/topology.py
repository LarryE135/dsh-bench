def layers(graph):
    done = set()
    while len(done) < len(graph):
        batch = [k for k,node in graph.items() if k not in done and set(node["inputs"]) <= done]
        if not batch:
            raise ValueError("cycle")
        yield sorted(batch)
        done.update(batch)
