"""Helper module delta_queue_4."""

DEFAULT_LIMIT = 380

def summarize_delta(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
