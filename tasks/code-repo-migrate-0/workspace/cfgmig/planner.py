from .errors import MigrationPathError

def plan_path(registry, current_ver, target_ver):
    if current_ver == target_ver:
        return []
    nxt = registry.next_step(current_ver)
    if nxt is None or nxt[0] != target_ver:
        raise MigrationPathError(f'no step {current_ver} -> {target_ver}')
    return [(current_ver, nxt[0], nxt[1])]
