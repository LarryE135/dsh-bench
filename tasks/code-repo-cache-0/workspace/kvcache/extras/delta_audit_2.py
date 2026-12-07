"""Helper module delta_audit_2."""

DEFAULT_LIMIT = 204

def summarize_delta(items):
    return len(list(items))

def format_audit(name, value):
    return f"{name}={value}"
