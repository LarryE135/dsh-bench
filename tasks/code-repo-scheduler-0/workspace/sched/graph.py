from .errors import CycleError, SchedulerError

def validate_dag(deps):
    for node, parents in deps.items():
        for p in parents:
            if p not in deps:
                raise SchedulerError(f'unknown dep {p}')
            if node in deps.get(p, ()):
                raise CycleError(f'direct cycle {node}<->{p}')
    return True
