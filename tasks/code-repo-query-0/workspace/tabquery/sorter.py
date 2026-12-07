def sort_rows(rows, order_by):
    out = list(rows)
    for col, desc in reversed(order_by or []):
        out.sort(key=lambda r: r.get(col), reverse=bool(desc))
    return out
