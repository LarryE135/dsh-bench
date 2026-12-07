from sched import DAGRunner, TaskStatus

def test_linear_dag():
    r = DAGRunner()
    r.add_task('a', lambda: 1)
    r.add_task('b', lambda: 2, deps=['a'])
    out = r.run_all()
    assert out == {'a': 1, 'b': 2}
    assert r.status['b'] == TaskStatus.SUCCESS
