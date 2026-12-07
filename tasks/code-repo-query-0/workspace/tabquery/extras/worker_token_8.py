"""Helper module worker_token_8."""

DEFAULT_LIMIT = 243

def summarize_worker(items):
    return len(list(items))

def format_token(name, value):
    return f"{name}={value}"
