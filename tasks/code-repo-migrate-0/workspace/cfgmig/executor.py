import copy, json
from .planner import plan_path

class Migrator:
    def __init__(self, registry):
        self.registry = registry

    def migrate_file(self, path, target_ver, dry_run=False):
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        cur = copy.deepcopy(data)
        steps = plan_path(self.registry, cur['version'], target_ver)
        for _src, dst, fn in steps:
            cur = fn(cur)
            cur['version'] = dst
            with open(path, 'w', encoding='utf-8') as f:
                json.dump(cur, f, ensure_ascii=False, indent=2)
        return cur
