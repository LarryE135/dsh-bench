"""Helper module format_report_7."""

DEFAULT_LIMIT = 185

def summarize_format(items):
    return len(list(items))

def format_report(name, value):
    return f"{name}={value}"
