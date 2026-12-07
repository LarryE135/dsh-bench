"""Helper module stream_client_6."""

DEFAULT_LIMIT = 435

def summarize_stream(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
