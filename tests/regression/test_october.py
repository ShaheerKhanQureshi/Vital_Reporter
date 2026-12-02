"""October regression (slow: stages ~160 MB of XML). Enable with  CLVCR_RUN_REGRESSION=1
Paths: CLVCR_OCT_RAW, CLVCR_OCT_REF (defaults: the files supplied during development)."""
import os, sys, sqlite3, tempfile, unittest
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
from app.services.reconcile import reconcile_sheets
from app.services.regression import run_regression
from app.services.staging import inspect_workbook, stage_sheets

RAW = os.environ.get("CLVCR_OCT_RAW", "/mnt/user-data/uploads/VITALS_DATA_OCT.xlsx")
REF = os.environ.get("CLVCR_OCT_REF", "/mnt/user-data/uploads/October_Site_Vital_Compliance_2026.xlsx")


@unittest.skipUnless(os.environ.get("CLVCR_RUN_REGRESSION") == "1" and os.path.exists(RAW) and os.path.exists(REF), "regression files / flag not set")
class October(unittest.TestCase):
    def test_reproduces_benchmark(self):
        schemas, _o, _a = inspect_workbook(RAW)
        db = sqlite3.connect(os.path.join(tempfile.mkdtemp(), "s.sqlite"))
        db.execute("PRAGMA synchronous=OFF")
        stage_sheets(RAW, schemas, db)
        db.execute("CREATE INDEX ix ON raw(kmr,kvn,VitalTime)")
        reconcile_sheets(db, {s.sheet.index: s.sheet.name for s in schemas})
        rep = run_regression(db, REF, "October Site Vital Compliance")
        legacy = rep["production_policy"]
        for k, (engine, ref) in legacy["totals"].items():
            self.assertEqual(engine, ref, k)
        self.assertEqual(legacy["site_mismatches"], [])
        c = legacy["visit_mismatch_counts"]
        for f in ("site", "category", "expected", "actual", "timely", "missing_late", "status", "los_hours"):
            self.assertEqual(c.get("mismatch_" + f, 0), 0, f)
        self.assertEqual(legacy["only_in_engine"] + legacy["only_in_reference"], 0)
        alt = rep["alternative_exclude_text_visitno"]                # optional policy: differs only by the 19 text-VisitNo visits
        self.assertEqual((alt["only_in_engine"], alt["only_in_reference"]), (0, 19))


if __name__ == "__main__":
    unittest.main()
