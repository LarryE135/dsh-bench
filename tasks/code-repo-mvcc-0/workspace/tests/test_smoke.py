import copy
import unittest
from kvengine import run_session


class SmokeTests(unittest.TestCase):
    def test_basic_tx(self):
        snap = {'v': 2, 'ts': 1, 'versions': {'a': [[1, 10, 't1']]}, 'wal': []}
        commands = [['begin', 'T1'], ['get', 'T1', 'a'], ['put', 'T1', 'b', 20, 't2'], ['scan_range', 'T1', 'a', 'z'], ['commit', 'T1'], ['begin_ro', 'T2'], ['get', 'T2', 'b'], ['put', 'T2', 'b', 99, 't2'], ['commit', 'T2']]
        snap_copy = copy.deepcopy(snap)
        cmd_copy = copy.deepcopy(commands)
        out = run_session(snap, commands)
        self.assertEqual(snap, snap_copy)
        self.assertEqual(commands, cmd_copy)
        self.assertEqual(out, {'snapshot': {'v': 2, 'ts': 2, 'versions': {'a': [[1, 10, 't1']], 'b': [[2, 20, 't2']]}, 'wal': [[1, 'T1', 2, [['b', 20, 't2']], 22295]]}, 'results': ['ok', [10, 't1'], 'ok', [['a', 10, 't1'], ['b', 20, 't2']], 'committed:2', 'ok', [20, 't2'], 'err:readonly', 'committed:ro']})
