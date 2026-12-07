"""Helper module client_queue_3."""

DEFAULT_LIMIT = 217

def summarize_client(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
