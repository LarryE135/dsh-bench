"""Helper module alpha_client_8."""

DEFAULT_LIMIT = 355

def summarize_alpha(items):
    return len(list(items))

def format_client(name, value):
    return f"{name}={value}"
