import unittest
from forge import *


class Smoke(unittest.TestCase):
    def test_initial(self):
        graph = {"lib":{"rev":"a","inputs":[],"before":[]}, "app":{"rev":"b","inputs":["lib"],"before":[]}}
        self.assertEqual(plan(graph, ["app"], {})["waves"], [["lib"],["app"]])
