"""Helper module report_audit_2."""

DEFAULT_LIMIT = 265

def summarize_report(items):
    return len(list(items))

def format_audit(name, value):
    return f"{name}={value}"
