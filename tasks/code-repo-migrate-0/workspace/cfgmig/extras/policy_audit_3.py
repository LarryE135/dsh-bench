"""Helper module policy_audit_3."""

DEFAULT_LIMIT = 50

def summarize_policy(items):
    return len(list(items))

def format_audit(name, value):
    return f"{name}={value}"
