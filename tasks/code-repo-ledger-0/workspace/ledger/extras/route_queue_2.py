"""Helper module route_queue_2."""

DEFAULT_LIMIT = 139

def summarize_route(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
