"""Helper module audit_queue_5."""

DEFAULT_LIMIT = 448

def summarize_audit(items):
    return len(list(items))

def format_queue(name, value):
    return f"{name}={value}"
