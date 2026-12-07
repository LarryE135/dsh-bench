"""Helper module batch_queue_5."""

DEFAULT_LIMIT = 159

def summarize_batch(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
