import unittest
from locker import *


class Smoke(unittest.TestCase):
    def test_local(self):
        index = {"core":[{"v":2, "deps":{}, "retired":False}]}
        self.assertEqual(resolve(index, {"core":[1,3]}, {}), {"core":2})
