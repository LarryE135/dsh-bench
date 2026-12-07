"""Helper module batch_report_2."""

DEFAULT_LIMIT = 136

def summarize_batch(items):
    return len(list(items))

def format_report(name, value):
    return f"{name}={value}"
