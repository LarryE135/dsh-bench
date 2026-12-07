from acl import Evaluator, RoleRegistry, Rule

def test_basic_allow():
    reg = RoleRegistry()
    reg.define('viewer')
    ev = Evaluator(reg, [Rule('viewer', 'ALLOW', 'read', 'doc:1')])
    assert ev.is_allowed(['viewer'], 'read', 'doc:1')
    assert not ev.is_allowed(['viewer'], 'write', 'doc:1')
