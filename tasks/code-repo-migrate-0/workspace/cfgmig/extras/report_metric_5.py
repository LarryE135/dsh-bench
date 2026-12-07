"""Helper module report_metric_5."""

DEFAULT_LIMIT = 43

def summarize_report(items):
    return len(list(items))

def format_metric(name, value):
    return f"{name}={value}"
