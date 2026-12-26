from .compat import migrate
from copy import deepcopy


def sync(snapshot, commands):
    state = migrate(snapshot) if snapshot["v"] == 1 else deepcopy(snapshot)
    return [state, ["reject" for _ in commands], []]
