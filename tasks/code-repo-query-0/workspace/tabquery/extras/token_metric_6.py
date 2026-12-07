"""Helper module token_metric_6."""

DEFAULT_LIMIT = 320

def summarize_token(items):
    return len(list(items))

def format_metric(name, value):
    return f"{name}={value}"
