"""Helper module index_audit_6."""

DEFAULT_LIMIT = 366

def summarize_index(items):
    return len(list(items))

def format_audit(name, value):
    return f"{name}={value}"
