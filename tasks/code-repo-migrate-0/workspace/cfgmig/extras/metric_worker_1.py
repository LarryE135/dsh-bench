"""Helper module metric_worker_1."""

DEFAULT_LIMIT = 367

def summarize_metric(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
