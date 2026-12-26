import unittest
from shuttle import *


class Smoke(unittest.TestCase):
    def test_local(self):
        self.assertEqual(assign([["J",2,"w",0]], [["A",["w"],1,1]], {}), [["J","A"]])
