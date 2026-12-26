import unittest
from relay import sync


class Acceptance(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(
            sync(*({"v": 1, "wallet": {"a": 1}, "done": [], "pending": []}, [])),
            [
                {
                    "v": 2,
                    "balance": {"a": 1},
                    "seen": {},
                    "holds": {},
                    "queue": [],
                    "next": 1,
                },
                [],
                [],
            ],
        )
        self.assertEqual(
            sync(
                *(
                    {
                        "v": 2,
                        "balance": {"a": 15, "b": 2},
                        "seen": {"old": None},
                        "holds": {},
                        "queue": [[1, "m1"], [2, "m2"]],
                        "next": 3,
                    },
                    [["apply", "no", [["pay", "x", "b", 6]]]],
                )
            ),
            [
                {
                    "v": 2,
                    "balance": {"a": 15, "b": 2},
                    "seen": {"old": None},
                    "holds": {},
                    "queue": [[1, "m1"], [2, "m2"]],
                    "next": 3,
                },
                ["reject"],
                [],
            ],
        )
