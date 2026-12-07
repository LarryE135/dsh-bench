"""Helper module metric_queue_5."""

DEFAULT_LIMIT = 384

def summarize_metric(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
