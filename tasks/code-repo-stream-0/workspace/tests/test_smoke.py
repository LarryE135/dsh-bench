import unittest
from meter import *


class Smoke(unittest.TestCase):
    def test_one_part(self):
        _, emitted, rejected = replay(["a"], 10, [["set","a","x",1,2,4], ["mark","a",10]])
        self.assertEqual(emitted, [[0,4,1]])
        self.assertEqual(rejected, [])
