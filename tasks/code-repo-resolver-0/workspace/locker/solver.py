from .policy import allowed, priority


def resolve(catalog, roots, locked):
    result = {}
    while roots:
        name, bounds = roots.popitem()
        if name in result:
            continue
        choices = [it for it in catalog.get(name, []) if allowed(it, bounds, locked.get(name))]
        if not choices:
            return None
        selected = max(choices, key=priority)
        result[name] = selected["v"]
        roots.update(selected["deps"])
    return result
