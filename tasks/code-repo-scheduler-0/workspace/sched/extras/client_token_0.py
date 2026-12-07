"""Helper module client_token_0."""

DEFAULT_LIMIT = 487

def summarize_client(items):
    return len(list(items))

def format_token(name, value):
    return f"{name}={value}"
