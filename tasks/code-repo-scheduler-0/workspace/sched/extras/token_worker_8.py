"""Helper module token_worker_8."""

DEFAULT_LIMIT = 353

def summarize_token(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
