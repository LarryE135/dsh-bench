"""Helper module alpha_token_4."""

DEFAULT_LIMIT = 420

def summarize_alpha(items):
    return len(list(items))

def format_token(name, value):
    return f"{name}={value}"
