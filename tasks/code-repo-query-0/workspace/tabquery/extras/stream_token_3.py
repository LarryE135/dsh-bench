"""Helper module stream_token_3."""

DEFAULT_LIMIT = 240

def summarize_stream(items):
    return len(list(items))

def format_token(name, value):
    return f"{name}={value}"
