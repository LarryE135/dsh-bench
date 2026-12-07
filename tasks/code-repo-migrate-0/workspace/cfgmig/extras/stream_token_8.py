"""Helper module stream_token_8."""

DEFAULT_LIMIT = 365

def summarize_stream(items):
    return len(list(items))

def format_token(name, value):
    return f"{name}={value}"
