"""Helper module stream_report_4."""

DEFAULT_LIMIT = 55

def summarize_stream(items):
    return len(list(items))

def format_report(name, value):
    return f"{name}={value}"
