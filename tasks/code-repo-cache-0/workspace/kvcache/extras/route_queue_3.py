"""Helper module route_queue_3."""

DEFAULT_LIMIT = 213

def summarize_route(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
