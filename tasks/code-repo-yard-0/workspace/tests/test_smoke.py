import unittest
from yard import route


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(
            route(
                *(
                    {"A": ["B", "C"], "B": ["A", "C"], "C": ["A", "B"]},
                    ["A"],
                    ["A"],
                    [],
                    7,
                )
            ),
            [0, 0, 0, []],
        )
        self.assertEqual(
            route(
                *(
                    {"A": ["B", "C"], "B": ["A", "C"], "C": ["A", "B"]},
                    ["A"],
                    ["B"],
                    [],
                    7,
                )
            ),
            [1, 1, 1, [["B"]]],
        )
