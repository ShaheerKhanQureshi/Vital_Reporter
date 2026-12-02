import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.calculations.monitoring import compute_monitoring

MIN = 60_000
S = 1_000
ADM = 4_000_000_000_000


def calc(vit_min, los_min, iv, extra_ms=0):
    return compute_monitoring(ADM, ADM + los_min * MIN + extra_ms, [ADM + int(m * MIN) for m in vit_min], iv)


class ExpectedVitals(unittest.TestCase):
    def test_table_from_specification(self):
        for los_h, iv, exp in [(10, 120, 5), (8, 120, 4), (12, 120, 6), (10, 240, 2), (12, 240, 3), (3, 240, 0)]:
            self.assertEqual(calc([], los_h * 60, iv).expected, exp)
        self.assertEqual(compute_monitoring(ADM, ADM + int(3.9 * 3600_000), [], 120).expected, 1)   # 3.9h critical

    def test_los_shorter_than_interval_is_zero_expected_and_compliant(self):
        r = calc([30], 100, 120)
        self.assertEqual(r.expected, 0)
        self.assertTrue(r.compliant)

    def test_los_exactly_one_interval_requires_one_vital(self):
        self.assertEqual(calc([], 120, 120).expected, 1)
        self.assertFalse(calc([], 120, 120).compliant)

    def test_boundaries_not_rounded(self):
        self.assertEqual(compute_monitoring(ADM, ADM + 120 * MIN - 1, [], 120).expected, 0)   # 1 ms short


class Timing(unittest.TestCase):
    def test_vital_exactly_on_boundary_is_timely(self):
        r = calc([120, 240], 241, 120)
        self.assertTrue(r.compliant)
        self.assertEqual(r.timely, 2)

    def test_one_second_late_is_late(self):
        r = compute_monitoring(ADM, ADM + 241 * MIN, [ADM + 120 * MIN + S, ADM + 240 * MIN + S], 120)
        self.assertEqual(r.timely, 1)
        self.assertFalse(r.compliant)
        self.assertEqual(r.late_intervals, 1)

    def test_noncritical_boundaries(self):
        self.assertTrue(calc([239, 479], 480, 240).compliant)
        self.assertTrue(calc([240, 480], 480, 240).compliant)
        self.assertFalse(calc([241, 481], 482, 240).compliant)

    def test_five_expected_five_timely(self):
        r = calc([100, 200, 300, 400, 500], 600, 120)
        self.assertEqual((r.expected, r.timely, r.compliant, r.missing_late), (5, 5, True, 0))

    def test_five_expected_four_timely(self):
        r = calc([100, 200, 300, 400], 600, 120)
        self.assertEqual((r.expected, r.timely), (5, 4))
        self.assertFalse(r.compliant)
        self.assertGreaterEqual(r.missing_late, 1)

    def test_five_expected_one_late(self):
        r = calc([100, 200, 340, 440, 540], 600, 120)       # 140 min gap
        self.assertEqual(r.late_intervals, 1)
        self.assertFalse(r.compliant)
        self.assertEqual(r.timely, 4)

    def test_no_vitals(self):
        r = calc([], 600, 120)
        self.assertEqual((r.expected, r.actual, r.timely, r.compliant, r.missing_late), (5, 0, 0, False, 5))

    def test_admission_timestamp_is_not_a_vital(self):
        r = calc([0, 60, 120], 125, 120)
        self.assertEqual(r.actual, 3)          # kept in the raw actual count
        self.assertEqual(r.timely, 2)          # but never timely
        self.assertEqual(r.at_admission, 1)

    def test_vital_before_admission_never_timely(self):
        r = calc([-30, 100], 130, 120)
        self.assertEqual((r.actual, r.timely, r.before_admission), (2, 1, 1))

    def test_vital_after_discharge_never_timely(self):
        r = calc([100, 400], 130, 120)
        self.assertEqual((r.actual, r.timely, r.after_discharge), (2, 1, 1))

    def test_final_gap_to_discharge_exceeding_interval(self):
        r = calc([60, 120, 180], 400, 120)      # last vital 180, discharge 400 -> 220 > 120
        self.assertTrue(r.final_gap_late)
        self.assertFalse(r.compliant)

    def test_multiple_early_readings_then_excessive_gap(self):
        r = calc([10, 20, 30, 40, 300], 310, 120)
        self.assertFalse(r.compliant)
        self.assertEqual(r.late_intervals, 1)
        self.assertEqual(r.expected, 2)

    def test_missing_late_never_negative_and_capped_at_expected(self):
        r = calc([10, 20, 30, 40, 50, 700], 720, 120)
        self.assertLessEqual(r.missing_late, r.expected)
        self.assertGreaterEqual(r.missing_late, 0)

    def test_multiple_genuine_readings_each_counted(self):
        r = calc([10, 20, 30, 40, 50, 60], 70, 120)
        self.assertEqual((r.actual, r.timely, r.expected), (6, 6, 0))

    def test_negative_los_rejected(self):
        with self.assertRaises(ValueError):
            compute_monitoring(ADM, ADM - 1, [], 120)

    def test_all_or_nothing_even_when_timely_count_is_enough(self):
        # expected 4 (LOS 8h critical); 7 vitals clustered but one excessive gap -> still Non-Compliant
        r = calc([10, 20, 30, 40, 50, 60, 300, 420, 480], 480, 120)
        self.assertGreaterEqual(r.timely, r.expected)
        self.assertFalse(r.compliant)


if __name__ == "__main__":
    unittest.main()
