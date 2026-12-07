"""Helper module stream_policy_0."""

DEFAULT_LIMIT = 372

def summarize_stream(items):
    return len(list(items))

def format_policy(name, value):
    return f"{name}={value}"
