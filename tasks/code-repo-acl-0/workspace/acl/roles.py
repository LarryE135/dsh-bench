class RoleRegistry:
    def __init__(self):
        self._parents = {}

    def define(self, role, parents=()):
        self._parents[role] = list(parents)

    def expand(self, roles):
        out = set()
        for r in roles:
            out.add(r)
            out |= self.expand(self._parents.get(r, ()))
        return out
