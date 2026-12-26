import unittest
from history import query


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(
            query(
                *(
                    {"a": [[0, 10, 5], [10, 12, 5], [12, 15, 6]]},
                    [],
                    [[0, "a", 0, 2], [0, "c", 0, 1]],
                )
            ),
            {"reads": [[[0, 2, 5, 0]], [[0, 1, None, None]]], "failed": []},
        )
