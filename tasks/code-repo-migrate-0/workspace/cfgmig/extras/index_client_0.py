"""Helper module index_client_0."""

DEFAULT_LIMIT = 486

def summarize_index(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
