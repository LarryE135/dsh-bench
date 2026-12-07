"""Helper module stream_index_0."""

DEFAULT_LIMIT = 190

def summarize_stream(items):
    return len(list(items))

def format_index(name, value):
    return f"{name}={value}"
