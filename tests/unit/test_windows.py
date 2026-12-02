"""Window-based timely + complete five-parameter engine (methodology W1.0): independent expectations written by hand."""
import os, sys, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.calculations.windows import (COMPLIANT, NON_COMPLIANT, NOT_DUE, NOT_VERIFIABLE, SRC_MACHINE, SRC_MISSING, SRC_PRIMARY, VitalRow,
                                      evaluate_windows, select_parameter)

MIN = 60_000
FIVE = dict(HRate=110, RRate=30, Temp=37, Saturation=98, BloodPressure="120/80")


def row(minute, vo=None, sec=0, **vals):
    return VitalRow(int(minute * MIN + sec * 1000), vals, vo)


def ev(los_min, rows, interval=120):
    return evaluate_windows(0, int(los_min * MIN), interval, rows)


class SourceSelection(unittest.TestCase):
    def test_table(self):
        cases = [(110, 110, SRC_MACHINE, False), (110, 115, SRC_MACHINE, True), (110, None, SRC_PRIMARY, False), (None, 115, SRC_MACHINE, False),
                 (0, 115, SRC_MACHINE, False), (110, 0, SRC_PRIMARY, False), (None, None, SRC_MISSING, False), ("", "NULL", SRC_MISSING, False)]
        for p, m, src, dis in cases:
            s = select_parameter("HRate", p, m)
            self.assertEqual((s.source, s.disagree), (src, dis), (p, m))
        self.assertEqual(select_parameter("HRate", 110, 115).value, 115.0)          # machine value selected, never averaged

    def test_blood_pressure_validation_and_selection(self):
        self.assertEqual(select_parameter("BloodPressure", "100/60", "120/80").source, SRC_MACHINE)
        self.assertTrue(select_parameter("BloodPressure", "100/60", "120/80").disagree)
        self.assertEqual(select_parameter("BloodPressure", "100/60", "10//76").source, SRC_PRIMARY)       # invalid machine BP -> primary fallback
        self.assertEqual(select_parameter("BloodPressure", "0/60", "120/").source, SRC_MISSING)
        self.assertEqual(select_parameter("BloodPressure", "120 / 80", None).source, SRC_PRIMARY)

    def test_bloodsugar_never_counts_or_substitutes(self):
        r = ev(120, [row(30, HRate=1, RRate=1, Temp=1, Saturation=1, BloodSugar=5.5, BloodSugar_M=5.4)])      # glucose in place of BloodPressure
        self.assertEqual(r.windows[0].missing, ("BloodPressure",))
        self.assertEqual(r.status, NON_COMPLIANT)
        r2 = ev(120, [row(30, **FIVE, BloodSugar=5.5)])
        self.assertEqual(r2.status, COMPLIANT)                                   # presence of BloodSugar does not exclude the visit

    def test_bloodsugar_only_row_is_not_a_monitoring_record(self):
        r = ev(120, [row(30, BloodSugar=5.5, BloodSugar_M=5.5)])
        self.assertEqual((r.windows_with_records, r.rows_without_required, r.actual_records), (0, 1, 1))
        self.assertEqual(r.missing_windows, 1)


class WindowCompletion(unittest.TestCase):
    def test_five_fields_in_one_row(self):
        r = ev(120, [row(60, **FIVE)])
        self.assertEqual((r.timely_complete, r.status, r.windows[0].completion_ms), (1, COMPLIANT, 60 * MIN))

    def test_machine_and_primary_columns_mixed(self):
        r = ev(120, [row(60, HRate_M=110, RRate=30, Temp_M=37, Saturation=98, BloodPressure_M="120/80")])
        self.assertEqual(r.status, COMPLIANT)
        self.assertEqual((r.machine, r.primary), (3, 2))

    def test_spec_example_across_three_rows_plus_repeat(self):
        rows = [row(10, HRate=1, Saturation=2), row(25, RRate=1, Temp=3), row(40, BloodPressure="120/80"), row(60, HRate=1, Saturation=2)]
        r = ev(120, rows)
        w = r.windows[0]
        self.assertTrue(w.complete)
        self.assertEqual(w.completion_ms, 40 * MIN)                               # completion = timestamp of the fifth distinct parameter
        self.assertEqual((r.timely_complete, r.expected), (1, 1))                 # the 4th row does not create a second set

    def test_two_rows(self):
        r = ev(120, [row(10, HRate=1, RRate=1, Temp=1), row(20, Saturation=1, BloodPressure="90/60")])
        self.assertEqual(r.status, COMPLIANT)

    def test_repeated_hr_without_rr_and_repeated_sat_without_bp(self):
        rows = [row(5, HRate=1), row(15, HRate=1), row(25, HRate=1), row(35, Saturation=1), row(45, Saturation=1), row(55, RRate=1)]
        r = ev(120, rows)
        w = r.windows[0]
        self.assertEqual(w.present, ("HRate", "RRate", "Saturation"))              # 3 distinct parameters, not 6 measurements
        self.assertEqual(w.missing, ("Temp", "BloodPressure"))
        self.assertEqual(r.status, NON_COMPLIANT)

    def test_complete_exactly_at_deadline_is_timely(self):
        r = ev(120, [row(10, HRate=1, RRate=1, Temp=1, Saturation=1), row(120, BloodPressure="120/80")])
        self.assertEqual((r.windows[0].completion_ms, r.status), (120 * MIN, COMPLIANT))

    def test_fifth_parameter_one_second_late_belongs_to_next_window_and_window_stays_incomplete(self):
        r = ev(240, [row(10, HRate=1, RRate=1, Temp=1, Saturation=1), row(120, sec=1, BloodPressure="120/80")])
        self.assertFalse(r.windows[0].complete)
        self.assertEqual(r.windows[0].missing_later_in_stay, ("BloodPressure",))
        self.assertIn("completed after deadline", r.reason)
        self.assertEqual(r.windows[1].present, ("BloodPressure",))
        self.assertEqual((r.timely_complete, r.status), (0, NON_COMPLIANT))

    def test_two_complete_sets_in_one_window_count_once(self):
        r = ev(120, [row(10, **FIVE), row(50, **FIVE), row(100, **FIVE)])
        self.assertEqual((r.timely_complete, r.complete_windows, r.expected), (1, 1, 1))

    def test_missing_first_window_not_repaired_by_later_complete_window(self):
        r = ev(240, [row(150, **FIVE)])
        self.assertEqual((r.windows[0].records, r.windows[1].complete), (0, True))
        self.assertEqual((r.missing_windows, r.timely_complete, r.status), (1, 1, NON_COMPLIANT))
        self.assertIn("first required window incomplete", r.reason)
        self.assertEqual(r.ratio_text, "1 / 2")

    def test_same_timestamp_complementary_rows_combine(self):
        r = ev(120, [row(20, HRate=1, Saturation=1), row(20, RRate=1, Temp=1, BloodPressure="120/80")])
        self.assertEqual((r.timely_complete, r.windows[0].completion_ms), (1, 20 * MIN))

    def test_same_timestamp_duplicate_rows_do_not_inflate(self):
        r = ev(120, [row(20, HRate=1, Saturation=1), row(20, HRate=1, Saturation=1)])
        self.assertEqual((r.windows[0].present, r.timely_complete), (("HRate", "Saturation"), 0))

    def test_every_window_accounted_exactly_once(self):
        r = ev(600, [row(60, **FIVE), row(130, HRate=1), row(500, **FIVE)])
        self.assertEqual(r.expected, 5)
        self.assertEqual(r.complete_windows + r.incomplete_windows + r.missing_windows, 5)
        self.assertEqual((r.complete_windows, r.incomplete_windows, r.missing_windows), (2, 1, 2))


class AdmissionAndFirstVital(unittest.TestCase):
    def test_admission_time_vital_is_initial_assessment_not_a_check(self):
        r = ev(120, [row(0, **FIVE)])
        self.assertEqual((r.admission_records, r.windows[0].records, r.status), (1, 0, NON_COMPLIANT))
        self.assertEqual(r.within_30, "No post-admission vital")

    def test_first_vital_within_30_is_diagnostic_only(self):
        r = ev(120, [row(10, HRate=1), row(100, RRate=1, Temp=1, Saturation=1, BloodPressure="1/1")])
        self.assertEqual((r.within_30, r.first_delay_min), ("Yes", 10.0))
        self.assertEqual(r.status, COMPLIANT)                                     # not shifted, not a requirement
        late = ev(120, [row(31, **FIVE)])
        self.assertEqual((late.within_30, late.status), ("No", COMPLIANT))        # 30-minute indicator is not a requirement either

    def test_vitalorder_2_is_flagged_not_shifted(self):
        r = ev(240, [row(150, vo=2, **FIVE)])
        self.assertTrue(r.sequence_gap)
        self.assertEqual((r.windows[0].records, r.windows[1].complete), (0, True))   # window 1 NOT renumbered / shifted

    def test_without_vitalorder_calculation_works(self):
        r = ev(120, [row(10, **FIVE)])
        self.assertFalse(r.sequence_gap)
        self.assertEqual(r.status, COMPLIANT)


class Boundaries(unittest.TestCase):
    def test_los_shorter_than_one_interval_is_not_due(self):
        r = ev(119, [row(60, **FIVE)])
        self.assertEqual((r.expected, r.status, r.fulfilment, r.fragment_records), (0, NOT_DUE, None, 1))

    def test_los_exactly_one_interval_and_vital_at_discharge(self):
        r = ev(120, [row(120, **FIVE)])
        self.assertEqual((r.expected, r.status), (1, COMPLIANT))                  # deadline == discharge, inside window 1

    def test_partial_final_fragment_creates_no_check_and_is_not_credited(self):
        r = ev(250, [row(100, **FIVE), row(230, **FIVE), row(245, **FIVE)])
        self.assertEqual((r.expected, r.fragment_records, r.timely_complete, r.status), (2, 1, 2, COMPLIANT))
        self.assertEqual(r.windows[1].records, 1)                                  # the (240,250] record is credited to no window
        rescue = ev(250, [row(100, **FIVE), row(245, **FIVE)])                    # fragment record cannot rescue a missing window 2
        self.assertEqual((rescue.timely_complete, rescue.missing_windows, rescue.status), (1, 1, NON_COMPLIANT))

    def test_exact_multiple_of_intervals(self):
        r = ev(360, [row(120, **FIVE), row(240, **FIVE), row(360, **FIVE)])
        self.assertEqual((r.expected, r.timely_complete, r.status), (3, 3, COMPLIANT))

    def test_boundary_assignment_deadline_belongs_to_earlier_window_one_second_after_to_next(self):
        r = ev(240, [row(120, HRate=1), row(120, sec=1, RRate=1)])
        self.assertEqual(r.windows[0].present, ("HRate",))
        self.assertEqual(r.windows[1].present, ("RRate",))

    def test_vital_after_discharge_and_before_admission_ignored(self):
        r = ev(120, [row(121, **FIVE), row(-5, **FIVE)])
        self.assertEqual((r.outside_records, r.windows[0].records), (2, 0))

    def test_more_source_rows_than_expected_checks(self):
        r = ev(120, [row(m, **FIVE) for m in (10, 20, 30, 40, 50, 60, 70)])
        self.assertEqual((r.expected, r.actual_records, r.timely_complete), (1, 7, 1))

    def test_non_critical_interval(self):
        r = evaluate_windows(0, 480 * MIN, 240, [row(100, **FIVE), row(300, **FIVE)])
        self.assertEqual((r.expected, r.status), (2, COMPLIANT))

    def test_not_verifiable_when_parameter_sources_missing(self):
        r = evaluate_windows(0, 240 * MIN, 120, [row(10, **FIVE)], verifiable=False)
        self.assertEqual(r.status, NOT_VERIFIABLE)


class ComplianceMath(unittest.TestCase):
    def test_17_checks_8_complete_is_8_of_17_noncompliant(self):
        I = 120
        rows = [row(w * I - 30, **FIVE) for w in range(1, 9)]                     # windows 1..8 complete
        rows += [row(w * I - 30, HRate=1, Saturation=1) for w in range(9, 11)]    # windows 9,10 hold records but are incomplete
        r = ev(17 * I + 15, rows)
        self.assertEqual((r.expected, r.timely_complete, r.ratio_text), (17, 8, "8 / 17"))
        self.assertAlmostEqual(r.fulfilment * 100, 47.0588235294, places=9)
        self.assertEqual(r.status, NON_COMPLIANT)                                  # binary patient compliance = 0%
        self.assertEqual((r.windows_with_records, r.incomplete_windows, r.missing_windows), (10, 2, 7))

    def test_fully_compliant_visit(self):
        r = ev(600, [row(w * 120 - 10, **FIVE) for w in range(1, 6)])
        self.assertEqual((r.status, r.missing_windows, r.incomplete_windows, r.fulfilment), (COMPLIANT, 0, 0, 1.0))

    def test_no_rows_at_all(self):
        r = ev(240, [])
        self.assertEqual((r.expected, r.timely_complete, r.status, r.missing_windows), (2, 0, NON_COMPLIANT, 2))


if __name__ == "__main__":
    unittest.main()
