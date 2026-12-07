"""Helper module worker_alpha_1."""

DEFAULT_LIMIT = 212

def summarize_worker(items):
    return len(list(items))

def format_alpha(name, value):
    return f"{name}={value}"
