"""Helper module format_client_1."""

DEFAULT_LIMIT = 58

def summarize_format(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
