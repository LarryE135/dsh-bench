from .compat import next_batch


def schedule(services, rules, slots):
    if not next_batch(services):
        return [0, 0, 0, []]
    return None
