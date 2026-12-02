"""Regression tests for the production-hardening corrections (synthetic data only)."""
import json, os, shutil, sys, tempfile, threading, time, unittest, zipfile
from datetime import datetime, timedelta
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from helpers import *
from app.services.generate import generate, publish_atomic, LOCKED_MESSAGE
from app.calculations.timeutil import serial_to_ms, ms_to_serial


def small_workbook(d, rows=None, **kw):
    src = os.path.join(d, "in.xlsx")
    make_workbook(src, [("Raw", rows or visit_rows([0, 100, 200, 300, 400, 500, 600], 600), "visible")], **kw)
    return src


class AtomicOutput(unittest.TestCase):
    def test_cancel_after_workbook_creation_before_verification_leaves_nothing(self):
        d = tempfile.mkdtemp(); src = small_workbook(d); out = os.path.join(d, "o.xlsx")
        state = {"cancel": False}

        def prog(stage, frac):
            if stage == "Verify calculations and workbook":              # workbook already merged (privately) at this point
                state["cancel"] = True
        res = generate(src, out, 2026, 10, work_dir=d, progress=prog, should_cancel=lambda: state["cancel"])
        self.assertEqual(res.status, "cancelled")
        self.assertFalse(os.path.exists(out))
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_cancel_during_publish_stage_leaves_nothing(self):
        d = tempfile.mkdtemp(); src = small_workbook(d); out = os.path.join(d, "o.xlsx")
        state = {"cancel": False}
        res = generate(src, out, 2026, 10, work_dir=d, progress=lambda s, f: state.update(cancel=(s == "Publish completed report")),
                       should_cancel=lambda: state["cancel"])
        self.assertEqual(res.status, "cancelled")
        self.assertFalse(os.path.exists(out))

    def test_verification_failure_publishes_nothing_and_keeps_existing_file(self):
        import app.services.generate as g
        d = tempfile.mkdtemp(); src = small_workbook(d); out = os.path.join(d, "o.xlsx")
        open(out, "wb").write(b"previous good report")
        real = g.verify_output
        g.verify_output = lambda *a, **k: [("forced failure", False, "")]
        try:
            res = generate(src, out, 2026, 10, work_dir=d)
        finally:
            g.verify_output = real
        self.assertEqual(res.status, "failed")
        self.assertEqual(open(out, "rb").read(), b"previous good report")      # existing destination untouched
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_success_publishes_atomically_and_cleans_temp(self):
        d = tempfile.mkdtemp(); src = small_workbook(d); out = os.path.join(d, "o.xlsx"); work = os.path.join(d, "w")
        res = generate(src, out, 2026, 10, work_dir=work)
        self.assertEqual(res.status, "partial")
        self.assertTrue(zipfile.is_zipfile(out))
        self.assertEqual(os.listdir(work), [])                                  # private temp removed
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_locked_destination_is_reported_not_overwritten(self):
        d = tempfile.mkdtemp(); src = small_workbook(d); out = os.path.join(d, "o.xlsx")
        open(out, "wb").write(b"locked content")
        import builtins
        real_open = builtins.open

        def fake_open(path, mode="r", *a, **k):
            if os.path.abspath(str(path)) == os.path.abspath(out) and "+" in mode:
                raise PermissionError("locked")           # what Windows raises while Excel holds the file
            return real_open(path, mode, *a, **k)
        builtins.open = fake_open
        try:
            res = generate(src, out, 2026, 10, work_dir=d)
        finally:
            builtins.open = real_open
        self.assertEqual((res.status, res.message), ("failed", LOCKED_MESSAGE))
        self.assertEqual(open(out, "rb").read(), b"locked content")
        self.assertFalse(os.path.exists(out + ".partial"))

    def test_publish_atomic_replaces_whole_file(self):
        d = tempfile.mkdtemp(); a = os.path.join(d, "a"); b = os.path.join(d, "b")
        open(a, "wb").write(b"new"); open(b, "wb").write(b"old")
        publish_atomic(a, b)
        self.assertEqual(open(b, "rb").read(), b"new")


class DateSystems(unittest.TestCase):
    def test_1904_serial_conversion_equals_1900(self):
        s1900 = 46309.51234
        self.assertEqual(serial_to_ms(s1900), serial_to_ms(s1900 - 1462, 1, "1904"))
        self.assertAlmostEqual(ms_to_serial(serial_to_ms(s1900), "1904"), s1900 - 1462, places=6)

    def test_serials_in_leap_defect_zone_and_garbage_are_invalid(self):
        for bad in (0, -1, 30, 61 - 1e-6, 3_000_000, float("nan"), True, "x"):
            self.assertIsNone(serial_to_ms(bad))

    def test_same_visit_gives_identical_results_in_1900_and_1904_workbooks(self):
        rows = visit_rows([0, 100, 200, 300, 400, 500, 600], 600, mrno=1) + visit_rows([100, 300], 330, mrno=2, ward="Peads observation", er="LGH")
        a1900, _, p1900 = analyze([("Raw", rows, "visible")])
        a1904, _, p1904 = analyze([("Raw", rows, "visible")], epoch1904=True)
        from app.services.staging import workbook_date_system
        self.assertEqual((workbook_date_system(p1900), workbook_date_system(p1904)), ("1900", "1904"))
        f = lambda an: sorted((v.mrno, v.expected, v.actual, v.timely, v.status, v.adm_ms, v.dis_ms) for v in an.visits)
        self.assertEqual(f(a1900), f(a1904))

    def test_full_report_from_1904_source_verifies_and_uses_standard_epoch(self):
        d = tempfile.mkdtemp(); src = small_workbook(d, epoch1904=True); out = os.path.join(d, "o.xlsx")
        res = generate(src, out, 2026, 10, work_dir=d)
        self.assertEqual(res.status, "partial", res.message)
        self.assertTrue(all(ok for _n, ok, _d in res.verification))
        self.assertNotIn('date1904="1"', zipfile.ZipFile(out).read("xl/workbook.xml").decode())   # new management file: 1900 system
        self.assertTrue(any("1904" in w for w in res.warnings))


class TimestampPolicy(unittest.TestCase):
    def _an(self, mutate):
        rows = visit_rows([100, 200, 300], 330)
        mutate(rows)
        return analyze([("Raw", rows, "visible")])[0]

    def test_partially_missing_discharge_is_not_scored_from_convenient_rows(self):
        an = self._an(lambda r: r[1].__setitem__("DISCHARGE_DATE", "NULL"))
        self.assertEqual((an.total_visits, an.counts["visits_excluded_partial_timestamps"]), (0, 1))

    def test_partially_invalid_admission_excluded(self):
        an = self._an(lambda r: r[2].__setitem__("AdmissionTime", "garbage"))
        self.assertEqual((an.total_visits, an.counts["visits_excluded_partial_timestamps"]), (0, 1))

    def test_conflicting_admission_dates_excluded(self):
        an = self._an(lambda r: r[1].__setitem__("AdmissionTime", r[1]["AdmissionTime"] + timedelta(hours=1)))
        self.assertEqual((an.total_visits, an.counts["visits_excluded_conflicting_metadata"]), (0, 1))

    def test_conflicting_discharge_dates_excluded(self):
        an = self._an(lambda r: r[0].__setitem__("DISCHARGE_DATE", r[0]["DISCHARGE_DATE"] + timedelta(hours=3)))
        self.assertEqual(an.total_visits, 0)

    def test_unreadable_vital_time_makes_visit_unscorable(self):
        an = self._an(lambda r: r[1].__setitem__("VitalTime", "13:45"))
        self.assertEqual((an.total_visits, an.counts["visits_excluded_invalid_vitaltime"]), (0, 1))

    def test_null_vital_placeholder_row_is_not_an_actual_vital(self):
        an = self._an(lambda r: r[1].__setitem__("VitalTime", "NULL"))
        self.assertEqual(an.total_visits, 1)
        self.assertEqual(an.visits[0].actual, 2)

    def test_vitals_before_admission_and_after_discharge_are_counted_and_never_timely(self):
        rows = visit_rows([-30, 100, 400], 130)
        an = analyze([("Raw", rows, "visible")])[0]
        v = an.visits[0]
        self.assertEqual((v.actual, v.timely), (3, 1))
        self.assertEqual((an.counts["vitals_before_admission"], an.counts["vitals_after_discharge"]), (1, 1))

    def test_negative_los_excluded(self):
        an = self._an(lambda r: [x.__setitem__("DISCHARGE_DATE", x["AdmissionTime"] - timedelta(hours=1)) for x in r])
        self.assertEqual(an.counts["visits_excluded_negative_los"], 1)


class RowLimitOverflow(unittest.TestCase):
    def _rows(self, n):
        rows = []
        for i in range(n):
            rows += visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=910000000 + i, er="ASH" if i % 2 else "LGH")
        return rows

    def test_detail_table_overflows_to_continuation_sheets_without_loss(self):
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx"); out = os.path.join(d, "o.xlsx")
        make_workbook(src, [("Raw", self._rows(900), "visible")])
        res = generate(src, out, 2026, 10, work_dir=d, row_limit=400)           # tiny limit exercises the continuation path
        self.assertEqual(res.status, "partial", res.message)
        self.assertTrue(all(ok for _n, ok, _d in res.verification), [c for c in res.verification if not c[1]])
        import openpyxl
        names = openpyxl.load_workbook(out, read_only=True).sheetnames
        self.assertEqual(names[:3], ["October Main Compliance", "October Five-Parameter Sets", "October Patient Visit Detail"])
        self.assertEqual(names[3:], ["October Visit Detail 2", "October Visit Detail 3", "October Repeat Visit Review"])
        self.assertTrue(any("worksheet limit" in w for w in res.warnings))
        self.assertEqual(res.analysis.total_visits, 900)
        wb = openpyxl.load_workbook(out, read_only=True)
        n = sum(1 for n_ in [names[2]] + names[3:5] for r in wb[n_].iter_rows(min_row=6, values_only=True) if r[0])
        self.assertEqual(n, 900)                                                # every visit present exactly once across sheets


class MonthlyFromCombinedSource(unittest.TestCase):
    def test_each_month_from_one_combined_source_no_double_counting_and_no_split_encounters(self):
        rows = (visit_rows([100, 200], 230, mrno=1, adm=datetime(2026, 10, 10, 8, 0)) +
                visit_rows([100, 200, 300, 400], 3000, mrno=2, adm=datetime(2026, 10, 31, 22, 0)) +      # admitted Oct, discharged Nov
                visit_rows([100, 200], 230, mrno=3, adm=datetime(2026, 11, 2, 9, 0)))
        oct_an, _, _ = analyze([("Raw", rows, "visible"), ("Dup", rows[:3], "hidden")], month=10)
        nov_an, _, _ = analyze([("Raw", rows, "visible"), ("Dup", rows[:3], "hidden")], month=11)
        self.assertEqual(sorted(v.mrno for v in oct_an.visits), ["1", "2"])
        self.assertEqual(sorted(v.mrno for v in nov_an.visits), ["3"])
        v2 = one(oct_an, 2)
        self.assertEqual(v2.expected, 25)                                 # LOS NOT truncated at the month boundary
        self.assertEqual(nov_an.counts["visits_outside_reporting_period"], 2)
        self.assertEqual(oct_an.counts["rows_duplicate_sheet_records"], 3)

    def test_two_independent_workbooks_from_one_source(self):
        rows = visit_rows([100, 200], 230, mrno=1, adm=datetime(2026, 10, 10, 8, 0)) + visit_rows([100, 200], 230, mrno=3, adm=datetime(2026, 11, 2, 9, 0))
        d = tempfile.mkdtemp(); src = os.path.join(d, "in.xlsx"); make_workbook(src, [("Raw", rows, "visible")])
        o10, o11 = os.path.join(d, "oct.xlsx"), os.path.join(d, "nov.xlsx")
        r10, r11 = generate(src, o10, 2026, 10, work_dir=d), generate(src, o11, 2026, 11, work_dir=d)
        self.assertEqual((r10.status, r11.status), ("partial", "partial"))
        import openpyxl
        self.assertIn("October Main Compliance", openpyxl.load_workbook(o10, read_only=True).sheetnames)
        self.assertIn("November Five-Parameter Sets", openpyxl.load_workbook(o11, read_only=True).sheetnames)
        self.assertNotIn("November Main Compliance", openpyxl.load_workbook(o10, read_only=True).sheetnames)


class MalformedWorkbooks(unittest.TestCase):
    def _mutate(self, fn):
        d = tempfile.mkdtemp(); src = small_workbook(d); bad = os.path.join(d, "bad.xlsx")
        with zipfile.ZipFile(src) as zi, zipfile.ZipFile(bad, "w", zipfile.ZIP_DEFLATED) as zo:
            for n in zi.namelist():
                zo.writestr(n, fn(n, zi.read(n)))
        return d, bad

    def test_truncated_sheet_xml_gives_friendly_failure_not_crash(self):
        d, bad = self._mutate(lambda n, b: b[: len(b) // 2] if n == "xl/worksheets/sheet1.xml" else b)
        res = generate(bad, os.path.join(d, "o.xlsx"), 2026, 10, work_dir=d)
        self.assertIn(res.status, ("failed",))
        self.assertFalse(os.path.exists(os.path.join(d, "o.xlsx")))

    def test_xml_entity_bomb_does_not_expand(self):
        bomb = (b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">'
                b'<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">]><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>&c;</t></si></sst>')
        d, bad = self._mutate(lambda n, b: bomb if n == "xl/sharedStrings.xml" else b)
        t = time.time()
        res = generate(bad, os.path.join(d, "o.xlsx"), 2026, 10, work_dir=d)
        self.assertLess(time.time() - t, 20)
        self.assertIn(res.status, ("failed", "partial"))                 # never hangs / never expands entities

    def test_missing_workbook_parts(self):
        d, bad = self._mutate(lambda n, b: b)
        with zipfile.ZipFile(bad, "w") as z:
            z.writestr("xl/workbook.xml", "<workbook/>")
        res = generate(bad, os.path.join(d, "o.xlsx"), 2026, 10, work_dir=d)
        self.assertEqual(res.status, "failed")


class WorkerProcess(unittest.TestCase):
    """Process-based worker: real cancellation / termination, crash detection, cleanup."""

    def _manager(self):
        from app.jobs.manager import JobManager
        d = tempfile.mkdtemp()
        return JobManager(os.path.join(d, "work")), d

    def _spec(self, d, src, year=2026, month=10):
        return {"kind": "generate", "input_path": src, "stage_db": os.path.join(d, "stage.sqlite"), "registry_dir": os.path.join(d, "reg"),
                "months": [[year, month, os.path.join(d, "out.xlsx")]], "cutoff": None, "overrides": {}, "policies": {}}

    def _wait(self, job, secs=120):
        t = time.time()
        while job.state in ("queued", "running", "cancelling") and time.time() - t < secs:
            time.sleep(0.2)

    def test_worker_completes_and_publishes(self):
        m, d = self._manager(); src = small_workbook(d)
        job = m.submit(self._spec(d, src)); self._wait(job)
        self.assertEqual(job.state, "partial", job.message)
        self.assertTrue(os.path.exists(job.output_path))
        self.assertFalse(os.path.exists(job.dir))                         # job directory cleaned

    def test_cancel_terminates_a_running_worker_process(self):
        m, d = self._manager(); src = os.path.join(d, "big.xlsx")
        rows = []
        for i in range(6000):
            rows += visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=930000000 + i)
        make_workbook(src, [("Raw", rows, "visible")])
        job = m.submit(self._spec(d, src))
        for _ in range(100):
            if job.stage in ("Profile data quality", "Build eligible visits") or job.state != "running":
                break
            time.sleep(0.1)
        self.assertEqual(job.state, "running")
        pid = job.proc.pid
        self.assertTrue(m.cancel(job.id))
        self._wait(job, 60)
        self.assertEqual(job.state, "cancelled")
        self.assertIsNotNone(job.proc.poll())                             # process really ended
        self.assertFalse(os.path.exists(os.path.join(d, "out.xlsx")))
        self.assertFalse(os.path.exists(os.path.join(d, "out.xlsx.partial")))
        self.assertFalse(os.path.exists(job.dir))

    def test_forced_termination_when_worker_ignores_cooperative_cancel(self):
        m, d = self._manager(); m.grace_seconds = 0.2
        src = os.path.join(d, "big.xlsx")
        rows = []
        for i in range(6000):
            rows += visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=940000000 + i)
        make_workbook(src, [("Raw", rows, "visible")])
        job = m.submit(self._spec(d, src))
        time.sleep(0.5)
        job.cancel_requested = True
        job.proc.terminate()                                              # simulate a hard kill (Windows semantics)
        self._wait(job, 30)
        self.assertEqual(job.state, "cancelled")
        self.assertFalse(os.path.exists(os.path.join(d, "out.xlsx")))

    def test_worker_crash_is_detected_and_reported(self):
        m, d = self._manager(); src = small_workbook(d)
        job = m.submit(self._spec(d, src))
        job.proc.kill()
        self._wait(job, 30)
        self.assertIn(job.state, ("failed", "partial"))
        if job.state == "failed":
            self.assertIn("stopped unexpectedly", job.message)
            self.assertFalse(os.path.exists(os.path.join(d, "out.xlsx")))

    def test_shutdown_stops_running_worker(self):
        m, d = self._manager(); src = os.path.join(d, "big.xlsx")
        rows = []
        for i in range(6000):
            rows += visit_rows([100, 200, 300, 400, 500, 600], 600, mrno=950000000 + i)
        make_workbook(src, [("Raw", rows, "visible")])
        job = m.submit(self._spec(d, src)); time.sleep(0.5)
        m.shutdown()
        self.assertIsNotNone(job.proc.poll())
        self.assertFalse(os.path.exists(job.dir))

    def test_second_job_refused_while_one_is_active(self):
        m, d = self._manager(); src = small_workbook(d)
        j1 = m.submit(self._spec(d, src))
        self.assertIsNone(m.submit(self._spec(d, src)))
        self._wait(j1)


if __name__ == "__main__":
    unittest.main()
