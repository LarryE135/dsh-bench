import unittest
from gateway import replay


class Mobile(unittest.TestCase):
    def test_read_after_write(self):
        events = [
            ["open", "a", "shop", "17", "J", "en"],
            ["put", "shop", "17", 1, 600],
            ["finish", "a"],
            ["open", "b", "shop", "17", "J", "en"],
            ["finish", "b"],
        ]
        self.assertEqual(replay([["shop", "17", 500]], 2, events),
                         [["load", 1], ["ok", 2], [1, 500], ["load", 2], [2, 600]])

    def test_share(self):
        events = [["open", t, "s", "a", "m", "en"] for t in "ab"]
        events += [["finish", "b"], ["finish", "a"]]
        self.assertEqual(replay([], 1, events),
                         [["load", 1], ["join", 1], [0, None], [0, None]])
