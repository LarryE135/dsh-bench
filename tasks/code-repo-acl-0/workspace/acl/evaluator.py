from .matcher import match_resource

class Evaluator:
    def __init__(self, registry, rules):
        self.registry = registry
        self.rules = list(rules)

    def is_allowed(self, roles, action, resource):
        effective = self.registry.expand(roles)
        for rule in self.rules:
            if rule.role not in effective:
                continue
            if rule.action not in ('*', action):
                continue
            if match_resource(rule.resource, resource) and rule.effect == 'ALLOW':
                return True
        return False
