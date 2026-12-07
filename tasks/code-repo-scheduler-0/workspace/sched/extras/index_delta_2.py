"""Helper module index_delta_2."""

DEFAULT_LIMIT = 404

def summarize_index(items):
    return len(list(items))

def format_delta(name, value):
    return f"{name}={value}"
