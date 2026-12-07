"""Helper module delta_client_0."""

DEFAULT_LIMIT = 200

def summarize_delta(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
