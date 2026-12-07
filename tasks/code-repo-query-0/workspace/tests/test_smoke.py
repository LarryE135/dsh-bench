from tabquery import QueryEngine

def test_simple_where_sort():
    rows = [{'k': 'b', 'v': 2}, {'k': 'a', 'v': 1}]
    out = QueryEngine().execute(rows, order_by=[('v', False)])
    assert [r['k'] for r in out] == ['a', 'b']
