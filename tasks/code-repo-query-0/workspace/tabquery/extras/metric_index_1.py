"""Helper module metric_index_1."""

DEFAULT_LIMIT = 102

def summarize_metric(items):
    return len(list(items))

def format_index(name, value):
    return f"{name}={value}"
