import os, sys, unittest, tempfile, zipfile, zlib
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import *
from app.calculations.classify import classify_ward, visit_category
from app.services.analysis import SiteRow


class Visits(unittest.TestCase):
    def test_critical_10h_visit(self):
        an, _, _ = analyze([("Raw", visit_rows([0, 100, 200, 300, 400, 500, 600], 600), "visible")])
        v = one(an)
        self.assertEqual((v.category, v.interval_hours, v.expected, v.actual), ("Critical", 2, 5, 7))
        self.assertEqual(v.los_hours, 10.0)

    def test_noncritical_10h_visit(self):
        an, _, _ = analyze([("Raw", visit_rows([0, 200, 400], 600, ward="Peads observation"), "visible")])
        v = one(an)
        self.assertEqual((v.category, v.expected), ("Non-Critical", 2))

    def test_same_mrno_different_visitno_are_separate_visits(self):
        rows = visit_rows([100], 130, visit=1) + visit_rows([100], 130, visit=2) + visit_rows([100], 130, visit=3)
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(an.total_visits, 3)

    def test_multiple_genuine_readings_one_visit(self):
        an, _, _ = analyze([("Raw", visit_rows([10, 20, 30, 40], 50), "visible")])
        self.assertEqual(an.total_visits, 1)
        self.assertEqual(one(an).actual, 4)

    def test_priority3_excluded_int_and_text(self):
        rows = visit_rows([100], 130, mrno=1) + visit_rows([100], 130, mrno=2, pri=3) + visit_rows([100], 130, mrno=3, pri="3")
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual([v.mrno for v in an.visits], ["1"])
        self.assertEqual(an.counts["visits_priority3_excluded"], 2)
        self.assertEqual(an.counts["rows_priority3_excluded"], 2)

    def test_invalid_wards_exclude_whole_visit(self):
        base = visit_rows([100, 200], 230, mrno=1) + visit_rows([100, 200], 230, mrno=2, ward=0) + visit_rows([100], 130, mrno=3, ward="NULL")
        mixed = visit_rows([100, 200], 230, mrno=4)
        mixed[1]["Ward_Category"] = "NULL"           # one bad row invalidates the visit
        an, _, _ = analyze([("Raw", base + mixed + visit_rows([100], 130, mrno=5, ward=" "), "visible")])
        self.assertEqual([v.mrno for v in an.visits], ["1"])
        self.assertEqual(an.counts["visits_excluded_invalid_ward"], 4)

    def test_observation_case_insensitive(self):
        for w in ("OBSERVATION", "Neonatal Observation", "paeds observation"):
            self.assertEqual(classify_ward(w), "Non-Critical")
        for w in ("Neonatal Resus", "Fast Track", "Isolation", "Peads step down"):
            self.assertEqual(classify_ward(w), "Critical")
        self.assertIsNone(classify_ward(0))
        self.assertIsNone(classify_ward("NULL"))

    def test_mixed_wards_critical_if_any_critical(self):
        cat, disp, n, bad, allv = visit_category(["Peads observation", "Peads Resus", "Peads observation"])
        self.assertEqual((cat, disp, n, bad, allv), ("Critical", "Peads Resus", 2, False, "Peads observation | Peads Resus"))
        rows = visit_rows([100, 200], 230)
        rows[0]["Ward_Category"] = "Peads observation"
        an, _, _ = analyze([("Raw", rows, "visible")])
        v = one(an)
        self.assertEqual((v.category, v.multi_ward), ("Critical", True))
        self.assertEqual(an.counts["visits_multiple_wards"], 1)

    def test_missing_discharge_is_flagged_not_invented(self):
        rows = visit_rows([100], 130)
        for r in rows:
            r["DISCHARGE_DATE"] = "NULL"
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(an.total_visits, 0)
        self.assertEqual(an.counts["visits_excluded_missing_discharge"], 1)

    def test_negative_los(self):
        rows = visit_rows([100], 130)
        for r in rows:
            r["DISCHARGE_DATE"] = r["AdmissionTime"] - timedelta(hours=1)
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual((an.total_visits, an.counts["visits_excluded_negative_los"]), (0, 1))

    def test_invalid_timestamps(self):
        rows = visit_rows([100], 130, mrno=1)
        rows[0]["AdmissionTime"] = "not a date"
        rows2 = visit_rows([100], 130, mrno=2)
        rows2[0]["DISCHARGE_DATE"] = "garbage"
        an, _, _ = analyze([("Raw", rows + rows2, "visible")])
        self.assertEqual(an.total_visits, 0)
        self.assertEqual(an.counts["visits_excluded_invalid_admission"], 1)
        self.assertEqual(an.counts["visits_excluded_invalid_discharge"], 1)

    def test_conflicting_site_excluded_not_assigned(self):
        rows = visit_rows([100, 200], 230)
        rows[1]["ER"] = "LGH"
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual((an.total_visits, an.counts["visits_excluded_conflicting_metadata"]), (0, 1))

    def test_admission_outside_month_not_in_cohort(self):
        an, _, _ = analyze([("Raw", visit_rows([100], 130, adm=datetime(2026, 9, 30, 23, 0)), "visible")])
        self.assertEqual((an.total_visits, an.counts["visits_outside_reporting_period"]), (0, 1))

    def test_cohort_uses_admission_and_does_not_truncate_los(self):
        rows = visit_rows([100], 3000, adm=datetime(2026, 10, 31, 23, 0))
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(one(an).expected, 25)

    def test_text_visitno_retained_verbatim_and_flagged(self):
        rows = visit_rows([100], 130, visit="CMC") + visit_rows([100], 130, mrno=2)
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(an.total_visits, 2)                                  # NOT excluded
        v = one(an, 900000001, "CMC")
        self.assertTrue(v.text_visitno)
        self.assertEqual(an.counts["rows_text_visitno"], 1)
        self.assertEqual(an.counts["visits_text_visitno_eligible"], 1)

    def test_text_visitno_visits_keyed_by_mrno_and_text(self):
        rows = visit_rows([100], 130, visit="CMC") + visit_rows([100], 130, visit=1)
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(sorted(v.visitno for v in an.visits), ["1", "CMC"])

    def test_optional_exclude_policy_counts_but_removes(self):
        import dataclasses
        from app.config import DEFAULT_CONFIG
        rows = visit_rows([100], 130, visit="CMC")
        an, _, _ = analyze([("Raw", rows, "visible")], cfg=dataclasses.replace(DEFAULT_CONFIG, text_visitno_policy="exclude"))
        self.assertEqual((an.total_visits, an.counts["rows_invalid_visitno"]), (0, 1))

    def test_unusable_visitno_excluded(self):
        rows = visit_rows([100], 130, visit=0) + visit_rows([100], 130, mrno=2, visit="NULL") + visit_rows([100], 130, mrno=3, visit=-4)
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertEqual(an.total_visits, 0)
        self.assertEqual(an.counts["rows_invalid_visitno"], 3)

    def test_ward_source_values_preserved_exactly(self):
        rows = visit_rows([100, 200], 230, ward="  PEADS Step DOWN ")
        rows[1]["Ward_Category"] = "peads OBSERVATION"
        an, _, _ = analyze([("Raw", rows, "visible")])
        v = one(an)
        self.assertEqual(v.ward, "  PEADS Step DOWN ")                          # exact source string, not lower-cased/trimmed
        self.assertEqual(v.ward_all, "  PEADS Step DOWN  | peads OBSERVATION")
        self.assertEqual(v.category, "Critical")

    def test_identifiers_keep_precision_and_text(self):
        an, _, _ = analyze([("Raw", visit_rows([100], 130, mrno="0012345678901"), "visible")])
        self.assertEqual(an.visits[0].mrno, "0012345678901")

    def test_site_average_los_is_visit_weighted(self):
        rows = visit_rows([10] * 50, 120, mrno=1) + visit_rows([10], 600, mrno=2)     # 50 rows vs 1 row
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertAlmostEqual(an.sites[0].avg_los, (2.0 + 10.0) / 2)

    def test_site_status_exactly_50_is_compliant(self):
        s = SiteRow("X", "Critical", 2, visits=10, compliant=5)
        self.assertEqual(s.pct, 50.0)
        self.assertEqual(s.status(50.0), "Compliant")
        s.compliant = 4
        self.assertEqual(s.status(50.0), "Non-Compliant")

    def test_zero_expected_visit_is_compliant_baseline(self):
        an, _, _ = analyze([("Raw", visit_rows([10], 60), "visible")])
        v = one(an)
        self.assertTrue(v.zero_expected and v.compliant)
        self.assertEqual(an.counts["visits_zero_expected"], 1)

    def test_reconciliation_checks_pass(self):
        rows = visit_rows([100, 200, 300], 330, mrno=1) + visit_rows([300], 700, mrno=2, er="LGH", ward="Peads observation")
        an, _, _ = analyze([("Raw", rows, "visible")])
        self.assertTrue(an.reconciled)


class Sheets(unittest.TestCase):
    def test_contained_hidden_sheet_not_double_counted(self):
        rows = visit_rows([100, 200, 300], 330, mrno=1) + visit_rows([100], 130, mrno=2)
        an, rec, _ = analyze([("A", rows, "visible"), ("B", rows[:3], "hidden")])
        self.assertEqual(an.total_visits, 2)
        self.assertEqual(an.counts["rows_duplicate_sheet_records"], 3)
        self.assertEqual(rec.relationships[0].relation, "fully contained in")
        self.assertEqual(one(an, 1).actual, 3)

    def test_identical_and_disjoint_and_partial(self):
        r1 = visit_rows([100, 200], 230, mrno=1)
        r2 = visit_rows([100, 200], 230, mrno=2)
        _, rec, _ = analyze([("A", r1, "visible"), ("B", r1, "visible")])
        self.assertEqual(rec.relationships[0].relation, "identical")
        an, rec, _ = analyze([("A", r1, "visible"), ("B", r2, "visible")])
        self.assertEqual((rec.relationships[0].relation, an.total_visits), ("disjoint", 2))
        _, rec, _ = analyze([("A", r1 + r2[:1], "visible"), ("B", r1[:1] + r2, "visible")])
        self.assertEqual(rec.relationships[0].relation, "partially overlapping")

    def test_repeated_timestamps_within_one_sheet_are_kept(self):
        rows = visit_rows([100, 100, 100], 130)
        an, _, _ = analyze([("A", rows, "visible")])
        self.assertEqual(one(an).actual, 3)

    def test_visit_split_across_sheets_is_combined(self):
        a = visit_rows([100, 200], 400, mrno=1)
        b = visit_rows([300, 400], 400, mrno=1)
        an, rec, _ = analyze([("A", a, "visible"), ("B", b, "visible")])
        self.assertEqual(one(an, 1).actual, 4)
        self.assertEqual(rec.visits_split_across_sheets, 1)

    def test_conflicting_overlap_blocks(self):
        a = visit_rows([100], 130, mrno=1)
        b = visit_rows([100], 130, mrno=1)
        b[0]["adm_no"] = 99999                    # same visit + VitalTime, different content
        _, rec, _ = analyze([("A", a, "visible"), ("B", b, "visible")])
        self.assertTrue(rec.blocking_errors)

    def test_header_not_in_row_one_and_sheet_not_first(self):
        an, _, _ = analyze([("Raw", visit_rows([100], 130), "visible")], header_row=7,
                           extra_sheets=[("Notes", [["hello"]])])
        self.assertEqual(an.total_visits, 1)


class Schema(unittest.TestCase):
    def _hdr_wb(self, headers):
        from openpyxl import Workbook
        d = tempfile.mkdtemp(); p = os.path.join(d, "x.xlsx")
        wb = Workbook(); ws = wb.active
        for j, h in enumerate(headers):
            ws.cell(row=2, column=2 + j, value=h)
        wb.save(p)
        return p

    def test_missing_required_column_message(self):
        from app.services.generate import inspect_input
        p = self._hdr_wb(["MRNo", "VisitNo", "adm_no", "ER", "Priority", "Ward_Category", "AdmissionTime", "DISCHARGE_DATE"])
        ins = inspect_input(p, 2026, 10)
        self.assertFalse(ins.ok)
        self.assertIn('Required source field "VitalTime" was not found', ins.errors[0])

    def test_formatting_variant_is_recognised_automatically_but_unknown_is_not(self):
        from app.services.generate import inspect_input
        p = self._hdr_wb(["MRNo", "VisitNo", "ER", "Priority", "Ward_Category", "AdmissionTime", "Vital Time", "DISCHARGE_DATE", "Vitals Taken"])
        ins = inspect_input(p, 2026, 10)
        self.assertTrue(ins.ok, ins.errors)                                    # 'Vital Time' -> VitalTime (level A)
        self.assertTrue(any("Vitals Taken" in i for i in ins.info))             # unknown header listed, never fuzzy-mapped

    def test_duplicate_header_is_a_collision_not_silently_dropped(self):
        from app.services.generate import inspect_input
        p = self._hdr_wb(["MRNo", "VisitNo", "adm_no", "ER", "Priority", "Ward_Category", "AdmissionTime", "VitalTime", "DISCHARGE_DATE", "ER"])
        ins = inspect_input(p, 2026, 10)
        self.assertFalse(ins.ok)
        self.assertTrue(any("map to ER" in w for w in ins.warnings), ins.warnings)

    def test_not_a_workbook(self):
        from app.excel.reader import WorkbookError, discover_workbook
        d = tempfile.mkdtemp(); p = os.path.join(d, "x.xlsx"); open(p, "wb").write(b"not a zip")
        with self.assertRaises(WorkbookError):
            discover_workbook(p)


class FullRun(unittest.TestCase):
    def test_full_generation_three_sheets_and_source_preservation(self):
        from app.services.generate import generate
        rows = (visit_rows([0, 100, 200, 300, 400, 500, 600], 600, mrno=1) + visit_rows([100, 300], 330, mrno=2, ward="Peads observation", er="LGH")
                + visit_rows([50], 60, mrno=3, pri=3))
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx")
        make_workbook(src, [("Raw A", rows, "visible"), ("Raw B", rows[:7], "hidden")], extra_sheets=[("User notes", [["keep me"]])])
        before = open(src, "rb").read()
        out = os.path.join(d, "out.xlsx")
        res = generate(src, out, 2026, 10, work_dir=d)
        self.assertEqual(res.status, "partial", res.message)          # no five-reading fields -> partial, explicitly
        self.assertEqual(open(src, "rb").read(), before)               # original input never modified
        self.assertTrue(all(ok for _n, ok, _d in res.verification))
        import openpyxl
        wb = openpyxl.load_workbook(out, read_only=True)
        self.assertEqual(wb.sheetnames, ["October Main Compliance", "October Five-Parameter Sets", "October Patient Visit Detail", "October Repeat Visit Review"])
        ws = wb["October Five-Parameter Sets"]
        text = " ".join(str(c) for row in ws.iter_rows(values_only=True) for c in row if c)
        self.assertIn("Not Verifiable", text)
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_output_may_not_overwrite_input(self):
        from app.services.generate import generate
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx")
        make_workbook(src, [("Raw", visit_rows([100], 130), "visible")])
        self.assertEqual(generate(src, src, 2026, 10, work_dir=d).status, "failed")

    def test_cancel_leaves_no_output(self):
        from app.services.generate import generate
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx"); out = os.path.join(d, "o.xlsx")
        make_workbook(src, [("Raw", visit_rows([100], 130), "visible")])
        res = generate(src, out, 2026, 10, work_dir=d, should_cancel=lambda: True)
        self.assertEqual(res.status, "cancelled")
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
