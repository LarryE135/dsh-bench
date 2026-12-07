"""Helper module client_worker_6."""

DEFAULT_LIMIT = 328

def summarize_client(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
