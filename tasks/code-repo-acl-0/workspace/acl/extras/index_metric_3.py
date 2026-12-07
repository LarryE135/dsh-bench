"""Helper module index_metric_3."""

DEFAULT_LIMIT = 187

def summarize_index(items):
    return len(list(items))

def format_metric(name, value):
    return f"{name}={value}"
