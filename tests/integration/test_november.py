"""November-style source (Triage / Site Name / Visit Date / Vital Date Time / Ward Name, primary + _M machine fields, BloodSugar).
SYNTHETIC data reproducing the header structure described for 'VITALS DATA FROM 14th NOV - 30th NOV 2026.xlsx'."""
import os, sys, tempfile, unittest
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import *
import openpyxl
from app.config import MACHINE_COLUMNS, READING_COLUMNS
from app.services.generate import generate, prepare, preflight_payload
from app.services.staging import inspect_workbook
from app.validation.registry import MappingRegistry
from app.validation.schema_mapper import map_headers

PRIM = list(READING_COLUMNS)
COLS = (["MRNo", "VisitNo", "Priority", "ER", "AdmissionTime", "DISCHARGE_DATE", "VitalTime", "Ward_Category"] + PRIM + ["BloodSugar"]
        + list(MACHINE_COLUMNS) + ["BloodSugar_M"])
REN = {"MRNo": "MRNO", "Priority": "Triage", "ER": "Site Name", "AdmissionTime": "Visit Date", "DISCHARGE_DATE": "Discharge Date",
       "VitalTime": "Vital Date Time", "Ward_Category": "Ward Name"}
ADM = datetime(2026, 11, 15, 8, 0)


def vrow(mrno, minute, visit=1, er="LGH", los=240, pri="P1", ward="Peads Resus", **vals):
    return rec(mrno=mrno, visit=visit, er=er, pri=pri, ward=ward, adm=ADM, dis=ADM + timedelta(minutes=los), vital=ADM + timedelta(minutes=minute), **vals)


FULL = dict(HRate=110, RRate=30, Temp=37, Saturation=98, BloodPressure="120/80")
FULL_M = dict(HRate_M=110, RRate_M=30, Temp_M=37, Saturation_M=98, BloodPressure_M="120/80")


def dataset():
    r = []
    # 1 LGH: window 1 assembled from three rows (machine + primary mix), window 2 one full primary row -> 2/2
    r += [vrow(1, 10, HRate_M=110, Saturation_M=98), vrow(1, 25, RRate=30, Temp=37), vrow(1, 40, BloodPressure_M="120/80"), vrow(1, 200, **FULL)]
    # 2 UP-MOR: repeated HR only in window 1, full in window 2 -> 1/2
    r += [vrow(2, 10, er="UP-MOR", HRate=110), vrow(2, 40, er="UP-MOR", HRate=111), vrow(2, 70, er="UP-MOR", HRate=112), vrow(2, 200, er="UP-MOR", **FULL)]
    # 3 glucose-only rows: nothing counts
    r += [vrow(3, 30, BloodSugar=5.4, BloodSugar_M=5.5), vrow(3, 150, BloodSugar=5.4)]
    # 4 machine/primary disagreement but complete in both windows
    r += [vrow(4, 20, HRate=100, RRate=20, Temp=36, Saturation=90, BloodPressure="100/60", **FULL_M), vrow(4, 180, **FULL_M)]
    # 5 first window missing (first recording after first deadline)
    r += [vrow(5, 150, **FULL_M)]
    # 6 priority P3 -> excluded
    r += [vrow(6, 20, pri="P3", **FULL)]
    # 7 not due (LOS 100 min)
    r += [vrow(7, 50, los=100, **FULL)]
    # 8 repeat non-compliant patient: visits 1,2 non-compliant, visit 3 compliant
    r += [vrow(8, 20, visit=1, HRate=1), vrow(8, 20, visit=2, HRate=1), vrow(8, 20, visit=3, **FULL), vrow(8, 200, visit=3, **FULL)]
    return r


def build(d, cols=COLS, rows=None):
    src = os.path.join(d, "nov.xlsx")
    make_workbook(src, [("Nov", rows if rows is not None else dataset(), "visible")], columns=cols, rename=REN)
    return src


def approve_all(d, src):
    reg = MappingRegistry(os.path.join(d, "reg"))
    sc = inspect_workbook(src)[0][0]
    for m in sc.mapping.pending_conditional:
        reg.approve(sc.profile, m.canonical, m.header, "Test Reviewer", "unit-test approval of conditional mapping")
    return reg


class NovemberSchema(unittest.TestCase):
    def test_header_recognition_levels(self):
        d = tempfile.mkdtemp(); src = build(d)
        mp = inspect_workbook(src)[0][0].mapping
        self.assertEqual({m.header for m in mp.pending_conditional}, {"Triage", "Site Name", "Visit Date"})      # never automatic
        self.assertEqual({m.header for m in mp.ignored}, {"BloodSugar", "BloodSugar_M"})
        self.assertEqual(mp.used_headers["VitalTime"], "Vital Date Time")
        self.assertEqual(mp.used_headers["Ward_Category"], "Ward Name")
        self.assertEqual(mp.used_headers["DISCHARGE_DATE"], "Discharge Date")
        for p in READING_COLUMNS:
            self.assertIn(p, mp.columns); self.assertIn(p + "_M", mp.columns)
        self.assertFalse(mp.unknown)

    def test_unapproved_conditional_mappings_block_generation(self):
        d = tempfile.mkdtemp(); src = build(d)
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 11, d)
        self.assertEqual(res.status, "needs_review")

    def test_protected_columns_cannot_be_ignored_but_optional_can(self):
        h = {i + 1: n for i, n in enumerate(["MRNo", "VisitNo", "ER", "Priority", "Ward_Category", "AdmissionTime", "VitalTime", "DISCHARGE_DATE", "HRate_M", "Notes", "RRate"])}
        mp = map_headers(h, ignore=["HRate_M", "Notes", "RRate", "MRNo"])
        self.assertEqual(sorted(mp.ignore_refused), ["HRate_M", "MRNo", "RRate"])
        self.assertEqual([m.header for m in mp.ignored], ["Notes"])
        self.assertIn("HRate_M", mp.columns)

    def test_unfamiliar_underscore_m_field_is_not_assumed_machine(self):
        h = {1: "Pulse_M", 2: "MRNo", 3: "VisitNo", 4: "ER"}
        mp = map_headers(h)
        self.assertEqual([m.header for m in mp.unknown], ["Pulse_M"])


class NovemberEndToEnd(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp(); cls.src = build(cls.d); cls.reg = approve_all(cls.d, cls.src)
        cls.before = open(cls.src, "rb").read()
        cls.out = os.path.join(cls.d, "o.xlsx")
        cls.res = generate(cls.src, cls.out, 2026, 11, cls.d, approvals_fn=cls.reg.approvals_for, registry=cls.reg)
        ws = openpyxl.load_workbook(cls.out)["November Patient Visit Detail"]
        head = [c.value for c in ws[5]]
        cls.det = {(r[0], str(r[1])): dict(zip(head, r)) for r in ws.iter_rows(min_row=6, values_only=True) if r[0]}

    def test_completed_verified_and_source_untouched(self):
        self.assertEqual(self.res.status, "completed", self.res.message)
        self.assertTrue(all(ok for _n, ok, _d in self.res.verification), [c for c in self.res.verification if not c[1]])
        self.assertEqual(open(self.src, "rb").read(), self.before)

    def test_priority3_excluded_and_every_other_visit_present(self):
        self.assertEqual(sorted(self.det), [("1", "1"), ("2", "1"), ("3", "1"), ("4", "1"), ("5", "1"), ("7", "1"), ("8", "1"), ("8", "2"), ("8", "3")])

    def test_complete_set_formed_from_multiple_rows_and_machine_first(self):
        v = self.det[("1", "1")]
        self.assertEqual((v["Expected Checks"], v["Timely + Complete Windows"], v["Main Patient Status"]), (2, 2, "Compliant"))
        self.assertEqual(v["Main Timely + Complete / Expected"], '=P6&" / "&L6')
        self.assertEqual((v["Machine Source Used"], v["Primary Fallback Used"]), ("Yes", "Yes"))

    def test_repeated_readings_do_not_form_a_set(self):
        v = self.det[("2", "1")]
        self.assertEqual((v["Timely + Complete Windows"], v["Incomplete Required Windows"], v["Main Patient Status"]), (1, 1, "Non-Compliant"))
        self.assertIn("incomplete", v["Failure Reason"])

    def test_glucose_only_rows_do_not_count(self):
        v = self.det[("3", "1")]
        self.assertEqual((v["Actual Vital Records"], v["Monitoring Windows With Records"], v["Missing Required Windows"], v["Main Patient Status"]), (2, 0, 2, "Non-Compliant"))

    def test_machine_primary_disagreement_counted_machine_selected(self):
        v = self.det[("4", "1")]
        self.assertEqual((v["Main Patient Status"], v["Source Disagreement Flag"], v["Source Disagreements (n)"]), ("Compliant", "Yes", 5))

    def test_missing_first_window_identified_and_not_repaired(self):
        v = self.det[("5", "1")]
        self.assertEqual((v["Missing Required Windows"], v["Timely + Complete Windows"], v["Main Patient Status"]), (1, 1, "Non-Compliant"))
        self.assertIn("first required window incomplete", v["Failure Reason"])

    def test_not_due_visit(self):
        v = self.det[("7", "1")]
        self.assertEqual((v["Expected Checks"], v["Main Patient Status"]), (0, "Not Due"))

    def test_site_denominators_due_visits_only(self):
        an = self.res.analysis
        by = {(s.site, s.category): s for s in an.sites}
        lgh = by[("LGH", "Critical")]
        self.assertEqual((lgh.visits, lgh.due_visits, lgh.main_due), (8, 7, 7))           # visit 7 (Not Due) is outside the denominator
        self.assertEqual((lgh.main_compliant, lgh.main_noncompliant), (3, 4))
        self.assertAlmostEqual(lgh.main_pct, 100.0 * 3 / 7)
        up = by[("UP-MOR", "Critical")]
        self.assertEqual((up.main_compliant, up.main_noncompliant, up.main_pct), (0, 1, 0.0))

    def test_repeat_visit_review_sheet(self):
        ws = openpyxl.load_workbook(self.out)["November Repeat Visit Review"]
        head = [c.value for c in ws[4]]
        rows = [dict(zip(head, r)) for r in ws.iter_rows(min_row=5, values_only=True) if r[0]]
        self.assertEqual([(r["MRNo"], str(r["VisitNo"])) for r in rows], [("8", "1"), ("8", "2")])
        self.assertEqual((rows[0]["Total Eligible Visits"], rows[0]["Due Visits"], rows[0]["Non-Compliant Due Visits"]), (3, 3, 2))

    def test_audit_trail_recorded(self):
        events = [e["event"] for e in self.reg.read_audit()]
        self.assertIn("mapping_approved", events); self.assertIn("generation_completed", events)


class NovemberVariants(unittest.TestCase):
    def test_missing_mandatory_parameter_makes_main_not_verifiable(self):
        d = tempfile.mkdtemp()
        cols = [c for c in COLS if c not in ("BloodPressure", "BloodPressure_M")]
        src = build(d, cols); reg = approve_all(d, src)
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 11, d, approvals_fn=reg.approvals_for)
        self.assertEqual(res.status, "partial", res.message)
        self.assertTrue(all(v.main_status in ("Not Verifiable", "Not Due") for v in res.analysis.visits))
        self.assertTrue(any(v.status for v in res.analysis.visits))                        # historical engine still ran

    def test_machine_only_columns_are_enough(self):
        d = tempfile.mkdtemp()
        cols = [c for c in COLS if c not in PRIM]
        rows = []
        for r in dataset():
            r = dict(r)
            for p in PRIM:
                if r.get(p) is not None and r.get(p + "_M") is None:
                    r[p + "_M"] = r[p]
            rows.append(r)
        src = build(d, cols, rows); reg = approve_all(d, src)
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 11, d, approvals_fn=reg.approvals_for)
        self.assertEqual(res.status, "completed", res.message)

    def test_ignore_request_for_mandatory_parameter_cannot_bypass_check(self):
        d = tempfile.mkdtemp()
        src = build(d); reg = approve_all(d, src)
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 11, d, approvals_fn=reg.approvals_for,
                       ignore=None)
        self.assertEqual(res.status, "completed")
        sc = inspect_workbook(src, reg.approvals_for, None, ["HRate", "HRate_M", "BloodSugar"])[0][0]
        self.assertTrue(sc.readings_available)                                              # refused: both HRate sources still mapped
        self.assertEqual(sorted(sc.mapping.ignore_refused), ["HRate", "HRate_M"])

    def test_preflight_aggregates_machine_primary_counts_without_prompts(self):
        d = tempfile.mkdtemp(); src = build(d); reg = approve_all(d, src)
        p = prepare(src, os.path.join(d, "s.sqlite"), reg.approvals_for)
        try:
            pl = preflight_payload(p, "nov.xlsx")
        finally:
            p.db.close()
        t = pl["parameter_sources"]["total"]
        self.assertGreater(t["machine"], 0); self.assertGreater(t["primary"], 0); self.assertEqual(t["disagree"], 5)
        roles = {c["header"]: c for c in pl["columns"]}
        self.assertEqual(roles["BloodSugar"]["action"], "ignored")
        self.assertEqual(roles["HRate_M"]["role"], "Mandatory parameter source")
        self.assertFalse(roles["HRate_M"]["ignorable"])
        self.assertTrue(roles["Triage"]["approval_required"] or roles["Triage"]["canonical"] == "Priority")


if __name__ == "__main__":
    unittest.main()
