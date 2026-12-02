"""Independent re-computation of the October results.

Uses NONE of app/calculations or app/services/analysis: own grouping, own eligibility rules (written afresh from
the specification), Decimal/datetime timestamps and tests/oracle.py (a due-time simulation). The only shared code is
the staged SQLite copy of the raw rows. Results are compared (a) with the engine and (b) with the reference report.

usage: python scripts/independent_october_check.py staged.sqlite [REFERENCE_REPORT.xlsx] [--out docs]
"""
import json, os, sqlite3, sys, time
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from oracle import oracle

EPOCH = datetime(1899, 12, 30)


def to_dt(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return EPOCH + timedelta(milliseconds=int((Decimal(repr(float(x))) * 86400000).quantize(Decimal(1))))


def main():
    db = sqlite3.connect(sys.argv[1])
    ref_path = sys.argv[2] if len(sys.argv) > 2 and not sys.argv[2].startswith("--") else None
    out_dir = sys.argv[sys.argv.index("--out") + 1] if "--out" in sys.argv else os.path.join(ROOT, "docs")
    t0 = time.time()
    notin = db.execute("SELECT COUNT(*) FROM raw WHERE sheet_idx=1 AND rh NOT IN (SELECT rh FROM raw WHERE sheet_idx=0)").fetchone()[0]
    print("rows of sheet 1 NOT present in sheet 0:", notin)
    oct0, oct1 = datetime(2026, 10, 1), datetime(2026, 11, 1)
    groups = defaultdict(list)
    for mr, vn, er, pri, ward, adm, vit, dis in db.execute(
            "SELECT MRNo,VisitNo,ER,Priority,Ward_Category,AdmissionTime,VitalTime,DISCHARGE_DATE FROM raw WHERE sheet_idx=0"):
        if str(mr) == "MRNo":
            continue
        if str(pri).strip() in ("3", "3.0"):
            continue
        groups[(str(mr), str(vn))].append((er, ward, adm, vit, dis))
    res, ex = {}, Counter()
    for key, rows in groups.items():
        if any(w is None or str(w).strip().lower() in ("", "null") or str(w).strip() in ("0", "0.0") for _e, w, *_ in rows):
            ex["invalid_ward"] += 1
            continue
        adm, dis = to_dt(rows[0][2]), to_dt(rows[0][4])
        if adm is None:
            ex["bad_adm"] += 1
            continue
        if not (oct0 <= adm < oct1):
            ex["outside_month"] += 1
            continue
        if dis is None:
            ex["no_discharge"] += 1
            continue
        if dis < adm:
            ex["negative_los"] += 1
            continue
        crit = any("observation" not in str(w).lower() for _e, w, *_ in rows)
        vit = [to_dt(r[3]) for r in rows]
        vit = [v for v in vit if v is not None]
        o = oracle(adm, dis, vit, 120 if crit else 240)
        o.update(site=str(rows[0][0]).strip(), cat="Critical" if crit else "Non-Critical",
                 los=(dis - adm).total_seconds() / 3600.0)
        res[key] = o
    print("independent eligible visits:", len(res), dict(ex), round(time.time() - t0), "s")
    sys.path.insert(0, ROOT)
    from app.services.analysis import build_visits
    from app.services.regression import load_reference
    lines = ["# Independent October verification", "",
             "Own grouping + own eligibility rules + `tests/oracle.py` (due-time simulation, Decimal/datetime timestamps); no engine code.", "",
             "Sheet-1 rows missing from sheet 0 (containment proof): **%d**" % notin, ""]
    summary = {"independent_visits": len(res), "exclusions": dict(ex)}
    # (a) vs engine (production policy, text VisitNo retained)
    an = build_visits(db, 2026, 10)
    eng = {(v.mrno, v.visitno): v for v in an.visits}
    only_i, only_e = set(res) - set(eng), set(eng) - set(res)
    diffs = Counter()
    for k in set(res) & set(eng):
        o, v = res[k], eng[k]
        for f, g in (("expected", v.expected), ("actual", v.actual), ("timely", v.timely), ("missing_late", v.missing_late),
                     ("compliant", v.compliant), ("site", v.site), ("cat", v.category)):
            if o[f] != g:
                diffs[f] += 1
        if abs(o["los"] - v.los_hours) > 1e-6:
            diffs["los"] += 1
    lines += ["## Independent vs engine", "", "* independent visits %d, engine visits %d, only-independent %d, only-engine %d" %
              (len(res), len(eng), len(only_i), len(only_e)), "* field mismatches over %d common visits: %s" % (len(set(res) & set(eng)), dict(diffs) or "none"), ""]
    summary["vs_engine"] = {"only_independent": len(only_i), "only_engine": len(only_e), "field_mismatches": dict(diffs)}
    tot = lambda f: sum(r[f] for r in res.values())
    lines += ["Independent totals: eligible %d, compliant %d, expected %d, actual %d, timely %d" % (
        len(res), sum(1 for r in res.values() if r["compliant"]), tot("expected"), tot("actual"), tot("timely")), ""]
    if ref_path:
        _k, ref_sites, ref_visits = load_reference(ref_path, "October Site Vital Compliance")
        rd = Counter()
        for k, o in res.items():
            r = ref_visits.get((k[0], k[1]))
            if r is None:
                rd["not_in_reference"] += 1
                continue
            for f, rf in (("expected", "Expected Vitals"), ("actual", "Actual Vitals"), ("timely", "Timely Vitals"), ("missing_late", "Missing/Late Vitals")):
                if o[f] != r[rf]:
                    rd[f] += 1
            if ("Compliant" if o["compliant"] else "Non-Compliant") != r["Visit Status"]:
                rd["status"] += 1
        lines += ["## Independent vs reference report", "", "* visits only in reference: %d; only independent: %d" %
                  (len(set(ref_visits) - set(res)), rd["not_in_reference"]), "* field mismatches: %s" % (dict(rd) or "none"), ""]
        summary["vs_reference"] = {"only_reference": len(set(ref_visits) - set(res)), "mismatches": dict(rd)}
    os.makedirs(out_dir, exist_ok=True)
    open(os.path.join(out_dir, "INDEPENDENT_VERIFICATION.md"), "w").write("\n".join(lines))
    json.dump(summary, open(os.path.join(out_dir, "INDEPENDENT_VERIFICATION.json"), "w"), indent=1)
    print("\n".join(lines))


if __name__ == "__main__":
    main()
