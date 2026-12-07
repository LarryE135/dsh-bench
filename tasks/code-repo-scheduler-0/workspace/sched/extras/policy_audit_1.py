"""Helper module policy_audit_1."""

DEFAULT_LIMIT = 114

def summarize_policy(items):
    return len(list(items))

def format_audit(name, value):
    return f"{name}={value}"
