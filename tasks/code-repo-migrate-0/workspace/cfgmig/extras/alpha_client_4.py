"""Helper module alpha_client_4."""

DEFAULT_LIMIT = 311

def summarize_alpha(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
