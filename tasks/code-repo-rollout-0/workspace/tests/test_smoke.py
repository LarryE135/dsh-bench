import unittest
from release import schedule


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(schedule(*({}, [], [])), [0, 0, 0, []])
        self.assertEqual(
            schedule(
                *(
                    {
                        "a": [0, 2, [2, 6], 5],
                        "b": [0, 2, [4, 2], 8],
                        "c": [0, 2, [3, 5], 9],
                    },
                    [],
                    [[1, []]],
                )
            ),
            None,
        )
