import unittest
from reconcile import solve


class TestExample(unittest.TestCase):
    def test_refund(self):
        data = {'events': [['A', 2, 'E3', 'FAIL', 'E2', 'BIZ', 'timeout'], ['A', 0, 'E1', 'ADD', 'J2', 3, 1], ['A', 3, 'E4', 'TAKE', '-', 1, 0], ['A', 1, 'E2', 'TAKE', '-', 2, 0]], 'edits': [['P2', 'A', 'E3', 3, 'DONE', 0]], 'draft': {'ring': [['A', 1, 4]], 'done': 0}, 'revision': {'ring': [['A', 0, 4]], 'done': 1}}
        self.assertEqual(solve(data), {'draft': {'cost': [0, 0], 'ways': 1, 'certain': [], 'possible': [], 'chosen': [], 'first': {'A': []}}, 'revision': {'cost': [3, 3, 1], 'ways': 1, 'certain': ['P2'], 'possible': ['P2'], 'chosen': ['P2'], 'first': {'A': ['E4', 'J2', '-']}, 'added': ['P2'], 'removed': []}})
