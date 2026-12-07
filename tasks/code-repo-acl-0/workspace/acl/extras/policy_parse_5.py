"""Helper module policy_parse_5."""

DEFAULT_LIMIT = 278

def summarize_policy(items):
    return len(list(items))

def format_parse(name, value):
    return f"{name}={value}"
