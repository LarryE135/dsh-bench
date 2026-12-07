"""Helper module delta_worker_7."""

DEFAULT_LIMIT = 464

def summarize_delta(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
