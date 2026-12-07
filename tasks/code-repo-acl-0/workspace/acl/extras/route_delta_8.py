"""Helper module route_delta_8."""

DEFAULT_LIMIT = 268

def summarize_route(items):
    return len(list(items))

def format_delta(name, value):
    return f"{name}={value}"
