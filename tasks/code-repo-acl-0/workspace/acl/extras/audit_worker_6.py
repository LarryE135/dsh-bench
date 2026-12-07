"""Helper module audit_worker_6."""

DEFAULT_LIMIT = 262

def summarize_audit(items):
    return len(list(items))

def format_worker(name, value):
    return f"{name}={value}"
