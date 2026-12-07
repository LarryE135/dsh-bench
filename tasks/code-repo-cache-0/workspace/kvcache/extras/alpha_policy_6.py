"""Helper module alpha_policy_6."""

DEFAULT_LIMIT = 269

def summarize_alpha(items):
    return len(list(items))

def format_policy(name, value):
    return f"{name}={value}"
