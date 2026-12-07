"""Helper module policy_delta_8."""

DEFAULT_LIMIT = 441

def summarize_policy(items):
    return len(list(items))

def format_delta(name, value):
    return f"{name}={value}"
