import json
from cfgmig import Migrator, StepRegistry

def test_single_hop(tmp_path):
    reg = StepRegistry()
    reg.register(1, 2, lambda d: {**d, 'upgraded': True})
    p = tmp_path / 'cfg.json'
    p.write_text(json.dumps({'version': 1}), encoding='utf-8')
    res = Migrator(reg).migrate_file(str(p), 2)
    assert res['version'] == 2 and res['upgraded'] is True
