import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.utils.ids import parse_priority, priority_format


class PriorityParsing(unittest.TestCase):
    def test_recognised_formats(self):
        for v, want in [(1, 1), (1.0, 1), ("1", 1), ("P1", 1), ("p1", 1), (" P1 ", 1), (2, 2), ("2", 2), ("P2", 2), ("p2", 2),
                        (3, 3), (3.0, 3), ("3", 3), ("P3", 3), ("p3", 3), (" p3\t", 3), ("1.0", 1)]:
            self.assertEqual(parse_priority(v), want, repr(v))

    def test_rejected_never_converted(self):
        for v in [None, "", "  ", "NULL", "n/a", True, False, 0, 4, -1, 1.5, 2.25, "1.5", "PX", "P4", "P0", "P 1", "P1.0", "P-1", "01",
                  "high", "P", "1P", float("nan"), float("inf"), "١", [], {}]:
            self.assertIsNone(parse_priority(v), repr(v))

    def test_format_labels(self):
        self.assertEqual(priority_format("P1"), "text P-prefixed (P1/P2/P3)")
        self.assertEqual(priority_format(2), "number (integer)")
        self.assertEqual(priority_format("PX"), "unrecognised text")
        self.assertEqual(priority_format(None), "blank")


if __name__ == "__main__":
    unittest.main()
