"""Helper module parse_queue_7."""

DEFAULT_LIMIT = 239

def summarize_parse(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
