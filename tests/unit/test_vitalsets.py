import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.calculations.sets import (VitalRecord, build_records, compute_set_compliance, invalid_readings, parse_blood_pressure, parse_reading)

H = 3_600_000
GOOD = dict(HRate=120, RRate=30, Temp=37.2, Saturation=98, BloodPressure="120/80")


def rec(h, ok=True):
    return VitalRecord(int(h * H), () if ok else ("Temp",))


class Readings(unittest.TestCase):
    def test_all_five_valid(self):
        self.assertEqual(invalid_readings(GOOD), ())

    def test_each_reading_missing(self):
        for k in GOOD:
            for blank in (None, "", "NULL"):
                self.assertEqual(invalid_readings(dict(GOOD, **{k: blank})), (k,), (k, blank))

    def test_each_reading_zero_or_negative(self):
        for k in ("HRate", "RRate", "Temp", "Saturation"):
            for bad in (0, 0.0, "0", -5, "-5"):
                self.assertEqual(invalid_readings(dict(GOOD, **{k: bad})), (k,), (k, bad))

    def test_invalid_numeric_text_and_nonfinite(self):
        for bad in ("abc", "12abc", "1e3", "nan", "inf", float("nan"), float("inf"), True, "1,5"):
            self.assertIsNone(parse_reading(bad), repr(bad))

    def test_numeric_strings_accepted(self):
        self.assertEqual(parse_reading(" 98.6 "), 98.6)
        self.assertEqual(parse_reading(120), 120.0)

    def test_blood_pressure_variants(self):
        self.assertEqual(parse_blood_pressure("120/80"), (120.0, 80.0))
        self.assertEqual(parse_blood_pressure("120 / 80"), (120.0, 80.0))
        for bad in ("0/80", "120/0", "10//76", "120/", "/80", "", None, "NULL", 120, "120-80", "a/b", "120/80/60", "-120/80"):
            self.assertIsNone(parse_blood_pressure(bad), repr(bad))
        self.assertEqual(invalid_readings(dict(GOOD, BloodPressure="10//76")), ("BloodPressure",))


class Compliance(unittest.TestCase):
    def test_five_expected_three_complete_is_3_of_5(self):
        r = compute_set_compliance(0, 10 * H, 120, [rec(2), rec(4, False), rec(6), rec(8, False), rec(10)])
        self.assertEqual((r.expected, r.recorded_checks, r.complete_recorded, r.incomplete_recorded), (5, 5, 3, 2))
        self.assertEqual(r.ratio_text, "3 / 5")
        self.assertAlmostEqual(r.completion, 0.6)
        self.assertEqual((r.status, r.combined, r.complete_timely), ("Non-Compliant", "Non-Compliant", 3))
        self.assertTrue(r.monitoring.compliant)                      # timing is fine: set completeness alone fails the patient

    def test_five_of_five_and_four_of_five(self):
        r = compute_set_compliance(0, 10 * H, 120, [rec(h) for h in (2, 4, 6, 8, 10)])
        self.assertEqual((r.ratio_text, r.status, r.combined), ("5 / 5", "Compliant", "Compliant"))
        r = compute_set_compliance(0, 10 * H, 120, [rec(2), rec(4), rec(6), rec(8, False), rec(10)])
        self.assertEqual((r.ratio_text, r.status), ("4 / 5", "Non-Compliant"))

    def test_complete_but_late_is_not_timely_and_not_combined_compliant(self):
        r = compute_set_compliance(0, 4 * H, 120, [rec(3), rec(4)])          # first check 3h after admission: late
        self.assertEqual(r.status, "Compliant")                              # both required sets are complete ...
        self.assertEqual(r.complete_timely, 1)                               # ... but only one was on time
        self.assertEqual(r.late_required, 1)
        self.assertEqual(r.combined, "Non-Compliant")

    def test_extra_records_do_not_hide_an_incomplete_required_check(self):
        recs = [rec(1, False), rec(2), rec(3), rec(4), rec(5), rec(6), rec(7)]
        r = compute_set_compliance(0, 8 * H, 120, recs)                       # E = 4; first required slot is incomplete
        self.assertEqual((r.expected, r.recorded_checks, r.surplus_records), (4, 7, 3))
        self.assertEqual(r.ratio_text, "3 / 4")
        self.assertEqual(r.status, "Non-Compliant")
        self.assertEqual(r.complete_recorded, 6)                              # real recorded count still shown

    def test_numerator_never_exceeds_expected(self):
        r = compute_set_compliance(0, 4 * H, 120, [rec(h) for h in (1, 2, 3, 4)])
        self.assertLessEqual(r.complete_required, r.expected)
        self.assertEqual(r.complete_recorded, 4)

    def test_missing_required_checks(self):
        r = compute_set_compliance(0, 10 * H, 120, [rec(2), rec(4)])
        self.assertEqual((r.missing_required, r.status, r.ratio_text), (3, "Non-Compliant", "2 / 5"))

    def test_zero_expected_is_not_applicable_no_division(self):
        r = compute_set_compliance(0, 90 * 60_000, 120, [rec(0.5)])
        self.assertEqual((r.expected, r.status), (0, "Not Applicable"))
        self.assertIsNone(r.completion)
        self.assertEqual(r.combined, "Compliant")                            # baseline monitoring policy preserved

    def test_record_at_admission_never_counts(self):
        r = compute_set_compliance(0, 2 * H, 120, [rec(0), rec(2)])
        self.assertEqual((r.recorded_checks, r.outside_stay_records), (1, 1))

    def test_duplicate_timestamps(self):
        rows = [(2 * H, GOOD), (2 * H, dict(GOOD)), (4 * H, GOOD), (4 * H, dict(GOOD, Temp=None))]
        recs = build_records(rows)
        self.assertEqual(len(recs), 2)
        self.assertTrue(recs[0].complete and recs[0].duplicates == 1)         # identical duplicate collapses
        self.assertTrue(recs[1].conflicting and not recs[1].complete)         # conflicting readings: incomplete, never merged
        r = compute_set_compliance(0, 4 * H, 120, recs)
        self.assertEqual(r.conflicting_records, 1)
        self.assertEqual(r.duplicate_rows, 2)


if __name__ == "__main__":
    unittest.main()
