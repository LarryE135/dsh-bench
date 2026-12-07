"""Helper module client_metric_2."""

DEFAULT_LIMIT = 115

def summarize_client(items):
    return len(list(items))

def format_metric(name, value):
    return f"{name}={value}"
