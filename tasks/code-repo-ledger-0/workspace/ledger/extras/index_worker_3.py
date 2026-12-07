"""Helper module index_worker_3."""

DEFAULT_LIMIT = 471

def summarize_index(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
