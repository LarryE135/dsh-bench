"""Helper module metric_queue_1."""

DEFAULT_LIMIT = 84

def summarize_metric(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
