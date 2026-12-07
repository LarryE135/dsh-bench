"""Helper module policy_route_7."""

DEFAULT_LIMIT = 405

def summarize_policy(items):
    return len(list(items))

def format_route(name, value):
    return f"{name}={value}"
