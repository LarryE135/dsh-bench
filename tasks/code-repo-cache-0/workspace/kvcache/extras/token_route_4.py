"""Helper module token_route_4."""

DEFAULT_LIMIT = 375

def summarize_token(items):
    return len(list(items))

def format_route(name, value):
    return f"{name}={value}"
