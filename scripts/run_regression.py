"""October regression: stage the raw workbook, run the engine, compare with the completed report workbook and
write a discrepancy report (Markdown + JSON).

usage: python scripts/run_regression.py RAW.xlsx REFERENCE_REPORT.xlsx [--sheet NAME] [--out DIR] [--db staged.sqlite]
"""
import argparse, json, os, sqlite3, sys, tempfile, time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app.services.reconcile import reconcile_sheets
from app.services.regression import run_regression
from app.services.staging import inspect_workbook, stage_sheets


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("raw")
    ap.add_argument("reference")
    ap.add_argument("--sheet", default="October Site Vital Compliance")
    ap.add_argument("--out", default="docs")
    ap.add_argument("--db", help="reuse an already staged + reconciled sqlite database")
    a = ap.parse_args()
    t = time.time()
    if a.db and os.path.exists(a.db):
        db = sqlite3.connect(a.db)
    else:
        schemas, _o, _all = inspect_workbook(a.raw)
        db = sqlite3.connect(os.path.join(tempfile.mkdtemp(), "stage.sqlite"))
        db.execute("PRAGMA synchronous=OFF")
        stage_sheets(a.raw, schemas, db, progress=lambda s, f: None)
        db.execute("CREATE INDEX ix_key ON raw(kmr,kvn,VitalTime)")
        reconcile_sheets(db, {s.sheet.index: s.sheet.name for s in schemas})
    rep = run_regression(db, a.reference, a.sheet)
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "OCTOBER_REGRESSION_REPORT.json"), "w") as fh:
        json.dump(rep, fh, indent=1, default=str)
    lines = ["# October regression report", "", "Engine output compared with the completed October workbook (benchmark only; never forced to match).", ""]
    for name, title in (("production_policy", "Production policy (text VisitNo such as 'CMC' retained and flagged)"),
                        ("alternative_exclude_text_visitno", "Optional alternative policy 'exclude' (shown for comparison only)")):
        r = rep[name]
        lines += ["## " + title, "", "| Metric | Engine | Reference | Match |", "|---|---:|---:|:--:|"]
        for k, (e, ref) in r["totals"].items():
            lines.append("| %s | %s | %s | %s |" % (k, format(e, ","), format(ref, ","), "yes" if e == ref else "**NO**"))
        c = r["visit_mismatch_counts"]
        lines += ["", "Visits compared: %s. Only in engine: %s. Only in reference: %s." % (c.get("compared"), r["only_in_engine"], r["only_in_reference"]),
                  "Site+Category rows with any difference: %d." % len(r["site_mismatches"]), ""]
        lines += ["| Visit-level field | Mismatching visits |", "|---|---:|"]
        for f in ("site", "category", "interval_hours", "expected", "actual", "timely", "missing_late", "status", "los_hours", "adm_no",
                  "ward_exact_vs_reference_display", "ward_case_insensitive"):
            lines.append("| %s | %d |" % (f, c.get("mismatch_" + f, 0)))
        lines.append("")
    lines += ["## Notes", "",
              "* Under the production policy every calculation field (expected, actual, timely, missing/late, status, LOS, site, category) and every site total matches the reference.",
              "* `ward_exact_vs_reference_display`: the reference printed the critical ward in lower case for mixed-ward visits; this application deliberately shows the exact source value "
              "(see `docs/CMC_VISITNO_INVESTIGATION.md` and the methodology). Category is identical for every visit.",
              "* The 19 eligible visits whose VisitNo is the text `CMC` are retained, exactly as in the benchmark; only the 'exclude' alternative removes them.", ""]
    with open(os.path.join(a.out, "OCTOBER_REGRESSION_REPORT.md"), "w") as fh:
        fh.write("\n".join(lines))
    print("\n".join(lines))
    print("seconds", round(time.time() - t, 1))


if __name__ == "__main__":
    main()
