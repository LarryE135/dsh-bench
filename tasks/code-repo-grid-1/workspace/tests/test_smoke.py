import unittest
from calc import recalc


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(
            recalc(*({"A1": 8}, [[{}, ["A1", "A2"]], [{"A1": None}, ["A1"]]])),
            [[8, 0], [0]],
        )
