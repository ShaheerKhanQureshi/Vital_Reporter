"""End-to-end tests of the smart workflow: priority formats, Dataset-A / Dataset-B style sources, validation gates,
three-sheet management workbook and failed-state behaviour. Synthetic data only."""
import os, re, sys, tempfile, unittest, zipfile
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import *
import openpyxl
from app.services.generate import generate, prepare, preflight_payload, _Invalid
from app.services.staging import inspect_workbook
from app.validation.registry import MappingRegistry

READ = ["HRate", "RRate", "Temp", "Saturation", "BloodPressure"]
COLS_B = ["MRNo", "VisitNo", "ER", "Priority", "AdmissionTime", "DISCHARGE_DATE", "VitalTime", "Ward_Category"] + READ
REN_B = {"MRNo": "MRNO", "ER": "loc_code", "AdmissionTime": "VISIT_DATE"}
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def good(**kw):
    d = dict(HRate=120, RRate=30, Temp=37, Saturation=98, BloodPressure="120/80")
    d.update(kw)
    return d


def visit_B(mrno, hours=(2, 4, 6, 8, 10), bad_idx=(), er="ASH", pri="P1", los=10, adm=T0, ward="Peads Resus", visit=1):
    dis = adm + timedelta(hours=los)
    out = []
    for i, h in enumerate(hours):
        r = rec(mrno=mrno, visit=visit, er=er, pri=pri, ward=ward, adm=adm, dis=dis, vital=adm + timedelta(hours=h), **good(Temp=None if i in bad_idx else 37))
        out.append(r)
    return out


def build(d, rows, columns=COLS_B, rename=REN_B, sheets=None):
    src = os.path.join(d, "in.xlsx")
    make_workbook(src, sheets or [("Aug-Oct", rows, "visible")], columns=columns, rename=rename)
    return src


def approved_registry(d, src):
    reg = MappingRegistry(os.path.join(d, "reg"))
    sc = inspect_workbook(src)[0][0]
    reg.approve(sc.profile, "AdmissionTime", "VISIT_DATE", "Test Reviewer", "unit-test approval")
    return reg


class PriorityEndToEnd(unittest.TestCase):
    """The original failure: P1/P2/P3 text priorities produced zero eligible visits."""

    def test_p_prefixed_priorities_are_eligible_and_p3_excluded(self):
        rows = (visit_rows([100, 200], 230, mrno=1, pri="P1") + visit_rows([100, 200], 230, mrno=2, pri="p2") +
                visit_rows([100, 200], 230, mrno=3, pri="P3") + visit_rows([100, 200], 230, mrno=4, pri=" P1 ") +
                visit_rows([100, 200], 230, mrno=5, pri=2) + visit_rows([100, 200], 230, mrno=6, pri="2"))
        an, _r, _p = analyze([("Oct", rows, "visible")])
        self.assertEqual(sorted(v.mrno for v in an.visits), ["1", "2", "4", "5", "6"])
        self.assertEqual(an.counts["visits_priority3_excluded"], 1)
        self.assertEqual(an.counts["visits_excluded_unknown_priority"], 0)
        self.assertEqual(one(an, 1).priority_raw, "P1")                    # original value preserved for traceability
        self.assertEqual(one(an, 4).priority_raw, "P1")
        self.assertEqual(one(an, 5).priority_raw, "2")

    def test_oct_p_prefixed_and_nov_numeric_in_one_workbook(self):
        oct_rows = visit_rows([100, 200], 230, mrno=1, pri="P1", adm=datetime(2026, 10, 5, 8))
        nov_rows = visit_rows([100, 200], 230, mrno=2, pri=1, adm=datetime(2026, 11, 5, 8))
        sheets = [("Oct", oct_rows, "visible"), ("Nov", nov_rows, "visible")]
        a10, _, _ = analyze(sheets, month=10)
        a11, _, _ = analyze(sheets, month=11)
        self.assertEqual((a10.total_visits, a11.total_visits), (1, 1))

    def test_unknown_priority_blocks_and_never_defaults(self):
        d = tempfile.mkdtemp()
        rows = visit_B(1) + visit_B(2, pri="PX") + visit_B(3, pri="PX")
        src = build(d, rows); reg = approved_registry(d, src)
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg)
        self.assertEqual(res.status, "needs_review")
        self.assertFalse(os.path.exists(os.path.join(d, "o.xlsx")))
        iss = [i for i in res.issues if i["kind"] == "unknown_priority"]
        self.assertEqual(len(iss), 1)
        self.assertEqual(iss[0]["category"], "block")                    # 2 of 3 visits = unexpectedly high rate: cannot be waved through
        self.assertIn("PX", iss[0]["detail"])

    def test_small_unknown_rate_can_be_excluded_only_under_explicit_policy(self):
        d = tempfile.mkdtemp()
        rows = []
        for i in range(40):
            rows += visit_B(100 + i)
        rows += visit_B(999, pri="PX")
        src = build(d, rows); reg = approved_registry(d, src); out = os.path.join(d, "o.xlsx")
        r1 = generate(src, out, 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg)
        self.assertEqual(r1.status, "needs_review")
        r2 = generate(src, out, 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg, policies={"exclude_unknown_priority": True})
        self.assertEqual(r2.status, "completed", r2.message)
        self.assertEqual(r2.analysis.total_visits, 40)
        self.assertEqual(r2.analysis.counts["visits_excluded_unknown_priority"], 1)


class ZeroEligibleProtection(unittest.TestCase):
    def test_wrong_month_gives_diagnostic_failure_not_green_reconciliation(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", visit_rows([100, 200], 230, mrno=1), "visible")])
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 12, d)
        self.assertEqual(res.status, "failed")
        self.assertTrue(any("October 2026" in x for x in res.diagnostics))
        self.assertFalse(os.path.exists(os.path.join(d, "o.xlsx")))

    def test_all_excluded_reports_reasons_and_publishes_nothing(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", visit_rows([100, 200], 230, mrno=1, ward="0"), "visible")])
        res = generate(src, os.path.join(d, "o.xlsx"), 2026, 10, d)
        self.assertEqual(res.status, "failed")
        self.assertIn("NOT a successful reconciliation", res.message)
        self.assertTrue(any("Ward_Category" in x for x in res.diagnostics))
        self.assertFalse(os.path.exists(os.path.join(d, "o.xlsx")))

    def test_reconciliation_fails_when_nothing_eligible(self):
        from app.services.analysis import run_reconciliation, Analysis
        from app.config import DEFAULT_CONFIG
        an = Analysis(2026, 10, 0, 1, None, DEFAULT_CONFIG)
        run_reconciliation(an)
        self.assertFalse(an.reconciled)


class DatasetBStyle(unittest.TestCase):
    """MRNO / loc_code / VISIT_DATE / five readings (Aug-Oct export structure)."""

    def test_visit_date_requires_approval_then_generates_with_3_of_5(self):
        d = tempfile.mkdtemp()
        rows = visit_B(1, bad_idx=(1, 3)) + visit_B(2) + visit_B(3, pri="P3")
        src = build(d, rows); out = os.path.join(d, "o.xlsx")
        reg = MappingRegistry(os.path.join(d, "reg"))
        r0 = generate(src, out, 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg)
        self.assertEqual(r0.status, "needs_review")                       # VISIT_DATE is never assumed to be AdmissionTime
        self.assertTrue(any(i["kind"] == "conditional_mapping" and not i["resolved"] for i in r0.issues))
        reg = approved_registry(d, src)
        r1 = generate(src, out, 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg)
        self.assertEqual(r1.status, "completed", r1.message)
        self.assertTrue(all(ok for _n, ok, _d in r1.verification))
        wb = openpyxl.load_workbook(out)
        ws = wb["October Patient Visit Detail"]
        head = [c.value for c in ws[5]]
        rows_ = {r[0]: dict(zip(head, r)) for r in ws.iter_rows(min_row=6, values_only=True) if r[0]}
        self.assertEqual(sorted(rows_), ["1", "2"])                       # P3 excluded; each visit individually present
        v1 = rows_["1"]
        self.assertEqual((v1["Expected Checks"], v1["Actual Vital Records"], v1["Monitoring Windows With Records"], v1["Complete Five-Parameter Windows"]), (5, 5, 5, 3))
        self.assertEqual((v1["Timely + Complete Windows"], v1["Incomplete Required Windows"], v1["Missing Required Windows"]), (3, 2, 0))
        self.assertEqual(v1["Main Patient Status"], "Non-Compliant")
        self.assertEqual(v1["Historical Monitoring Status"], "Compliant")     # the two methods differ and are reported separately
        self.assertEqual(v1["Priority"], "P1")
        self.assertEqual(v1["ER / Site"], "ASH")
        self.assertIn("Temp", v1["Failure Reason"])
        self.assertEqual(v1["Main Timely + Complete / Expected"], '=P6&" / "&L6')
        cached = openpyxl.load_workbook(out, data_only=True)["October Patient Visit Detail"]
        self.assertEqual(cached["T6"].value, "3 / 5")
        self.assertEqual(cached["S6"].value, "3 / 5")
        self.assertEqual(rows_["2"]["Main Patient Status"], "Compliant")

    def test_er_and_loc_code_conflict_blocks_until_policy(self):
        d = tempfile.mkdtemp()
        cols = ["MRNo", "VisitNo", "ER", "SiteB", "Priority", "AdmissionTime", "DISCHARGE_DATE", "VitalTime", "Ward_Category"]
        rows = []
        for i in range(30):
            for r in visit_rows([100, 200], 230, mrno=500 + i):
                r["SiteB"] = "ASH"; rows.append(r)
        for r in visit_rows([100, 200], 230, mrno=999):
            r["SiteB"] = "LGH"; rows.append(r)                            # conflicts with ER=ASH
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", rows, "visible")], columns=cols, rename={"SiteB": "loc_code"})
        out = os.path.join(d, "o.xlsx")
        r1 = generate(src, out, 2026, 10, d)
        self.assertEqual(r1.status, "needs_review")
        self.assertTrue(any(i["kind"] == "site_column_conflict" for i in r1.issues))
        r2 = generate(src, out, 2026, 10, d, policies={"exclude_site_conflicts": True})
        self.assertEqual(r2.status, "partial", r2.message)
        self.assertEqual(r2.analysis.total_visits, 30)
        self.assertEqual(r2.analysis.counts["visits_excluded_site_column_conflict"], 1)

    def test_loc_code_alone_maps_to_ER(self):
        d = tempfile.mkdtemp()
        src = build(d, visit_B(1)); reg = approved_registry(d, src); out = os.path.join(d, "o.xlsx")
        sc = inspect_workbook(src, reg.approvals_for)[0][0]
        self.assertEqual(sc.mapping.used_headers["ER"], "loc_code")
        self.assertEqual(sc.mapping.applied_levels["ER"], "B")
        self.assertEqual(sc.mapping.used_headers["MRNo"], "MRNO")
        res = generate(src, out, 2026, 10, d, approvals_fn=reg.approvals_for, registry=reg)
        self.assertEqual(res.status, "completed", res.message)
        self.assertEqual(res.analysis.visits[0].er, "ASH")
        ws = openpyxl.load_workbook(out)["October Main Compliance"]
        text = " ".join(str(c.value) for r in ws.iter_rows() for c in r if c.value)
        self.assertIn('"loc_code" -> ER', text)                               # mapping applied is documented in the report
        self.assertIn("VISIT_DATE", text)

    def test_profile_approval_does_not_apply_to_other_layouts(self):
        d = tempfile.mkdtemp()
        src = build(d, visit_B(1)); reg = approved_registry(d, src)
        d2 = tempfile.mkdtemp()
        src2 = build(d2, visit_B(1), columns=COLS_B + ["Extra"], rename=REN_B)        # different header layout
        res = generate(src2, os.path.join(d2, "o.xlsx"), 2026, 10, d2, approvals_fn=reg.approvals_for)
        self.assertEqual(res.status, "needs_review")


class DatasetAStyle(unittest.TestCase):
    def test_monitoring_only_source_marks_sets_unavailable_never_zero(self):
        d = tempfile.mkdtemp(); src = os.path.join(d, "a.xlsx"); out = os.path.join(d, "o.xlsx")
        rows = visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=1, pri="P1", adm=datetime(2026, 10, 5, 8)) + \
            visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=2, pri=1, adm=datetime(2026, 11, 5, 8))
        make_workbook(src, [("Oct", rows[:6], "visible"), ("Nov", rows[6:], "visible")])
        res = generate(src, out, 2026, 11, d)
        self.assertEqual(res.status, "partial")
        self.assertEqual(res.analysis.set_status, "unavailable")
        wb = openpyxl.load_workbook(out)
        det = wb["November Patient Visit Detail"]
        row = [c.value for c in det[6]]
        self.assertIn("Not Verifiable", row)
        self.assertEqual(row[22], "Not Verifiable")                              # main status
        self.assertEqual(row[23], "Compliant")                                   # historical status still available
        self.assertEqual(row[11], 5)                                             # expected checks still known
        self.assertNotIn(0, row[13:18])
        self.assertIn("Not Verifiable", " ".join(str(c.value) for r in wb["November Five-Parameter Sets"].iter_rows() for c in r if c.value))
        main = wb["November Main Compliance"]
        text = " ".join(str(c.value) for r in main.iter_rows() for c in r if c.value)
        self.assertIn("Not Verifiable", text)


class ManagementWorkbook(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        rows = (visit_B(1, bad_idx=(1, 3)) + visit_B(2) + visit_B(3, er="LGH", ward="Peads observation", hours=(4, 8), los=9) +
                visit_B(4, er="LGH", los=1, hours=(0.5,)))
        cls.src = build(cls.d, rows); reg = approved_registry(cls.d, cls.src)
        cls.out = os.path.join(cls.d, "o.xlsx")
        cls.before = open(cls.src, "rb").read()
        cls.res = generate(cls.src, cls.out, 2026, 10, cls.d, approvals_fn=reg.approvals_for, registry=reg)

    def test_generated_and_verified(self):
        self.assertEqual(self.res.status, "completed", self.res.message)
        self.assertTrue(all(ok for _n, ok, _d in self.res.verification))
        self.assertEqual(open(self.src, "rb").read(), self.before)

    def test_three_primary_sheets_plus_one_supporting_no_raw(self):
        names = openpyxl.load_workbook(self.out, read_only=True).sheetnames
        self.assertEqual(names, ["October Main Compliance", "October Five-Parameter Sets", "October Patient Visit Detail", "October Repeat Visit Review"])

    def test_no_frozen_panes_filters_charts_formulas(self):
        z = zipfile.ZipFile(self.out)
        for n in z.namelist():
            if n.startswith("xl/worksheets/sheet"):
                x = z.read(n).decode()
                self.assertNotIn("<pane", x)
                self.assertIn("<autoFilter", x)
        self.assertEqual(len([n for n in z.namelist() if re.match(r"xl/charts/chart\d+\.xml", n)]), 4)
        wb = openpyxl.load_workbook(self.out)
        for ws in wb.worksheets:
            self.assertIsNone(ws.freeze_panes)
        mon = wb["October Main Compliance"]
        formulas = [c.value for r in mon.iter_rows() for c in r if isinstance(c.value, str) and c.value.startswith("=")]
        self.assertTrue(any("IFERROR(G" in f for f in formulas))
        self.assertTrue(any('"Compliant","Non-Compliant"' in f for f in formulas))

    def test_every_eligible_visit_individually_and_zero_expected_visit(self):
        ws = openpyxl.load_workbook(self.out)["October Patient Visit Detail"]
        head = [c.value for c in ws[5]]
        rows = {r[0]: dict(zip(head, r)) for r in ws.iter_rows(min_row=6, values_only=True) if r[0]}
        self.assertEqual(sorted(rows), ["1", "2", "3", "4"])
        self.assertEqual(len(head), 36)
        self.assertEqual(rows["4"]["Expected Checks"], 0)
        self.assertEqual(rows["4"]["Main Patient Status"], "Not Due")                 # never divided by zero, never a failure
        self.assertEqual(rows["4"]["Historical Monitoring Status"], "Compliant")      # historical zero-expected policy preserved
        self.assertEqual(rows["3"]["Category"], "Non-Critical")
        self.assertEqual(rows["3"]["Interval Hours"], 4)

    def test_site_aggregation_matches_visits(self):
        wb = openpyxl.load_workbook(self.out, data_only=True)
        got = {}
        for r in wb["October Main Compliance"].iter_rows(values_only=True):
            if r[1] in ("Critical", "Non-Critical") and isinstance(r[3], (int, float)):
                got[(r[0], r[1])] = (r[3], r[4], r[5], r[8], r[9])        # total, due, not due, main compliant, main non-compliant
        an = self.res.analysis
        want = {(s.site, s.category): (s.visits, s.due_visits, s.visits - s.due_visits, s.main_compliant, s.main_noncompliant) for s in an.sites}
        self.assertEqual(got, want)
        for s in an.sites:
            self.assertEqual(s.main_due, s.main_compliant + s.main_noncompliant)        # Due = Compliant + Non-Compliant
        sets = wb["October Five-Parameter Sets"]
        for r in sets.iter_rows(values_only=True):
            if r[1] in ("Critical", "Non-Critical") and isinstance(r[3], (int, float)):
                s = next(x for x in an.sites if (x.site, x.category) == (r[0], r[1]))
                self.assertEqual((r[3], r[4], r[8], r[14]), (s.due_visits, s.expected, s.timely_complete, s.main_compliant))

    def test_tampering_with_detail_is_detected_by_verification(self):
        from app.excel.verify import verify_output
        import shutil
        bad = os.path.join(self.d, "tamper.xlsx"); shutil.copy(self.out, bad)
        wb = openpyxl.load_workbook(bad)
        wb["October Patient Visit Detail"]["W6"] = "Compliant"                       # flip a main status
        wb.save(bad)
        ver = verify_output(bad, self.res.analysis, ["October Main Compliance", "October Five-Parameter Sets", "October Patient Visit Detail"])
        self.assertFalse(all(ok for _n, ok, _d in ver))

    def test_dropped_visit_row_detected(self):
        from app.excel.verify import verify_output
        import shutil
        bad = os.path.join(self.d, "drop.xlsx"); shutil.copy(self.out, bad)
        wb = openpyxl.load_workbook(bad)
        wb["October Patient Visit Detail"].delete_rows(7)
        wb.save(bad)
        ver = verify_output(bad, self.res.analysis, ["October Main Compliance", "October Five-Parameter Sets", "October Patient Visit Detail"])
        self.assertFalse(all(ok for _n, ok, _d in ver))


class PreflightAndMonths(unittest.TestCase):
    def test_preflight_reports_full_scan_months_priorities_without_generating(self):
        d = tempfile.mkdtemp()
        rows = (visit_rows([100, 200], 230, mrno=1, pri="P1", adm=datetime(2026, 10, 5, 8)) + visit_rows([100, 200], 230, mrno=2, pri="P3", adm=datetime(2026, 10, 6, 8)) +
                visit_rows([100, 200], 230, mrno=3, pri=2, adm=datetime(2026, 11, 5, 8)) + visit_rows([100, 200], 230, mrno=4, pri="PX", adm=datetime(2026, 11, 6, 8)))
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Oct", rows[:4], "visible"), ("Nov", rows[4:], "visible")])
        p = prepare(src, os.path.join(d, "s.sqlite"))
        try:
            pl = preflight_payload(p, "in.xlsx")
        finally:
            p.db.close()
        self.assertEqual(pl["scan"], "complete")
        self.assertEqual([m["label"] for m in pl["months"]], ["October 2026", "November 2026"])
        self.assertEqual(pl["priority_visits"]["P1"], 1); self.assertEqual(pl["priority_visits"]["P3"], 1)
        self.assertEqual(pl["priority_visits"]["P2"], 1); self.assertEqual(pl["priority_visits"]["unknown"], 1)
        self.assertEqual(pl["priority"]["Oct"]["P3_rows"], 2)                       # by worksheet
        self.assertEqual(pl["priority"]["November 2026"]["unknown_rows"], 2)         # by month
        self.assertNotEqual(pl["ready"], "Yes")
        self.assertTrue(any(i["kind"] == "unknown_priority" for i in pl["issues"]))

    def test_staged_data_reused_second_time(self):
        d = tempfile.mkdtemp()
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", visit_rows([100, 200], 230, mrno=1), "visible")])
        db = os.path.join(d, "s.sqlite")
        p1 = prepare(src, db); p1.db.close()
        p2 = prepare(src, db); self.assertTrue(p2.reused); p2.db.close()

    def test_two_months_two_workbooks_via_generate_month(self):
        from app.services.generate import generate_month
        d = tempfile.mkdtemp()
        rows = visit_rows([100, 200], 230, mrno=1, adm=datetime(2026, 10, 5, 8)) + visit_rows([100, 200], 230, mrno=2, adm=datetime(2026, 11, 5, 8))
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", rows, "visible")])
        p = prepare(src, os.path.join(d, "s.sqlite"))
        try:
            r10 = generate_month(p, src, os.path.join(d, "10.xlsx"), 2026, 10, d)
            r11 = generate_month(p, src, os.path.join(d, "11.xlsx"), 2026, 11, d)
        finally:
            p.db.close()
        self.assertEqual((r10.status, r11.status), ("partial", "partial"))
        self.assertEqual((r10.analysis.total_visits, r11.analysis.total_visits), (1, 1))


class FailedStateAndGui(unittest.TestCase):
    def test_hidden_attribute_always_wins_in_css(self):
        css = open(os.path.join(ROOT, "frontend/static/css/app.css")).read()
        self.assertIn("[hidden]{display:none !important}", css)
        self.assertLess(css.index("[hidden]{display:none !important}"), css.index(".btn{"))

    def test_download_buttons_are_only_created_for_verified_success(self):
        js = open(os.path.join(ROOT, "frontend/static/js/app.js")).read()
        self.assertIn('["completed","partial"].includes(j.state)&&files.length', js)
        html = open(os.path.join(ROOT, "frontend/templates/index.html")).read()
        self.assertNotIn("btnDownload", html)                                # no static download link that could show on failure
        self.assertIn('id="btnCancel" class="btn danger" hidden', html)
        self.assertIn('id="btnGen" class="btn primary" disabled', html)
        for label in ("Completed", "Partially Completed", "Needs User Review", "Failed", "Cancelled"):
            self.assertIn(label, js)

    def test_server_refuses_download_for_failed_or_missing_job(self):
        from app.jobs.manager import Job
        os.environ.setdefault("CLVCR_DATA_DIR", tempfile.mkdtemp())
        import threading, urllib.request, urllib.error
        from app.server import create_server
        httpd, state, port = create_server()
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            j = Job("failedjob", tempfile.mkdtemp(), state="failed"); j.outputs = []; state.jobs.jobs["failedjob"] = j
            ok = Job("fake", tempfile.mkdtemp(), state="completed"); ok.outputs = []; state.jobs.jobs["fake"] = ok   # claims success but has no file
            for jid in ("failedjob", "fake", "nosuch"):
                req = urllib.request.Request("http://127.0.0.1:%d/api/download/%s?t=%s" % (port, jid, state.guard.token))
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(req)
                self.assertEqual(cm.exception.code, 404)
        finally:
            httpd.shutdown(); httpd.server_close()

    def test_job_manager_never_exposes_output_after_failure(self):
        from app.jobs.manager import JobManager
        import time
        d = tempfile.mkdtemp(); m = JobManager(os.path.join(d, "w"))
        src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", visit_rows([100], 130, mrno=1, ward="0"), "visible")])
        out = os.path.join(d, "o.xlsx")
        job = m.submit({"kind": "generate", "input_path": src, "stage_db": os.path.join(d, "s.sqlite"), "registry_dir": os.path.join(d, "reg"),
                        "months": [[2026, 10, out]], "overrides": {}, "policies": {}})
        t = time.time()
        while job.state in ("queued", "running") and time.time() - t < 60:
            time.sleep(0.2)
        self.assertEqual(job.state, "failed")
        self.assertEqual(job.outputs, [])
        self.assertIsNone(job.output_path)
        self.assertFalse(os.path.exists(out))


if __name__ == "__main__":
    unittest.main()
