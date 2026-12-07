from .grouper import group_and_aggregate
from .sorter import sort_rows

class QueryEngine:
    def execute(self, rows, where=None, group_by=None, aggs=None, having=None, order_by=None):
        cur = [r for r in rows if where(r)] if where else list(rows)
        if having:
            cur = [r for r in cur if having(r)]
        if group_by is not None:
            cur = group_and_aggregate(cur, group_by, aggs)
        if order_by:
            cur = sort_rows(cur, order_by)
        return cur
