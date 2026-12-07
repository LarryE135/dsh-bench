"""Helper module token_stream_5."""

DEFAULT_LIMIT = 10

def summarize_token(items):
    return len(list(items))

def format_stream(name, value):
    return f"{name}={value}"
