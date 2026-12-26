import unittest
from draft import merge


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(
            merge(*(["a", "b"], ["a", "b", "c"], ["a", "b"])),
            {"words": ["a", "b", "c"], "conflicts": []},
        )
        self.assertEqual(
            merge(*(["a", "b"], ["a", "b"], ["a", "c"])),
            {"words": ["a", "c"], "conflicts": []},
        )
