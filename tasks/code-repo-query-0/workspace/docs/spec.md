# 内存表查询引擎规格

1. 排序与 NULL：`sort_rows(rows, order_by)` 支持多列排序 `[(col, desc_bool), ...]`，
   无论升序还是降序，`None` 必须始终排在该列非空值之后（`NULLS LAST`），且相等行保持原顺序稳定。
2. 聚合函数：`compute_agg(spec, group_rows)` 支持：
   - `('count', '*')`：返回组内总行数；
   - `('count', col)`：返回该列非 `None` 的个数；
   - `('sum', col)`：非 `None` 值之和，全为 `None` 时返回 `None`；
   - `('avg', col)`：非 `None` 值的算术平均，全为 `None` 时返回 `None`。
3. 执行顺序：`QueryEngine.execute(rows, where=None, group_by=None, aggs=None, having=None, order_by=None)`
   必须严格按 `WHERE -> GROUP BY + AGGS -> HAVING -> ORDER BY` 执行（`having` 过滤的是聚合后的分组结果行）。
