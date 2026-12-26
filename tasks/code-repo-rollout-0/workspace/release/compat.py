def next_batch(services):
    return sorted(k for k, v in services.items() if v[0] < v[1])[:3]
