"""October regression comparison: engine output vs a previously completed report workbook.

The historical report is a *benchmark*, not an authority. Differences are reported, never forced away.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Dict, List, Optional, Tuple

from app.excel.reader import iter_sheet_rows, load_shared_strings, open_zip, discover_workbook
import dataclasses

from app.config import DEFAULT_CONFIG
from app.services.analysis import Analysis, build_visits

VISIT_HEADER = ["MRNo", "VisitNo", "adm_no", "ER", "Priority", "Site", "Ward_Category", "Category", "AdmissionTime",
                "DISCHARGE_DATE", "Calculated LOS Hours", "Interval Hours", "Expected Vitals", "Actual Vitals",
                "Timely Vitals", "Missing/Late Vitals", "Visit Compliance %", "Visit Status"]
SITE_HEADER = ["Site", "Category", "Interval Hours", "Total Unique Visits", "Compliant Visits", "Non-Compliant Visits",
               "Average LOS Hours", "Expected Vitals", "Actual Vitals", "Timely Vitals", "Compliance %", "Status"]


def load_reference(path: str, sheet_name: str):
    """Return (kpis, site_rows, visit_rows) parsed from a completed report sheet (found by header text)."""
    info = discover_workbook(path)
    part = next(s.part for s in info.sheets if s.name == sheet_name)
    zf = open_zip(path)
    shared = load_shared_strings(zf)
    site_rows: Dict[Tuple[str, str], dict] = {}
    visits: Dict[Tuple[str, str], dict] = {}
    kpi: dict = {}
    mode = None
    cols_v: Dict[str, int] = {}
    cols_s: Dict[str, int] = {}
    try:
        for rnum, cells in iter_sheet_rows(zf, part, shared):
            txt = {k: v for k, v in cells.items() if isinstance(v, str)}
            if mode is None and "Total Unique Visits" in txt.values() and "Site" in txt.values():
                cols_s = {v: k for k, v in txt.items() if v in SITE_HEADER}
                mode = "site"
                continue
            if mode == "site" and "MRNo" in txt.values() and "Visit Status" in txt.values():
                cols_v = {v: k for k, v in txt.items() if v in VISIT_HEADER}
                mode = "visit"
                continue
            if mode == "site":
                site = cells.get(cols_s["Site"])
                cat = cells.get(cols_s["Category"])
                if isinstance(site, str) and cat in ("Critical", "Non-Critical"):
                    site_rows[(site, cat)] = {h: cells.get(i) for h, i in cols_s.items()}
            elif mode == "visit":
                d = {h: cells.get(i) for h, i in cols_v.items()}
                visits[(str(d["MRNo"]), str(d["VisitNo"]))] = d
            elif mode is None and rnum == 5:
                kpi = dict(cells)
    finally:
        zf.close()
    return kpi, site_rows, visits


def compare(an: Analysis, ref_sites, ref_visits, tol: float = 1e-6) -> dict:
    out: dict = {"totals": {}, "site_mismatches": [], "visit_mismatch_counts": Counter(), "samples": {}}
    mine = {(v.mrno, v.visitno): v for v in an.visits}
    only_mine = sorted(set(mine) - set(ref_visits))
    only_ref = sorted(set(ref_visits) - set(mine))
    out["totals"] = {
        "eligible_visits": (len(mine), len(ref_visits)),
        "compliant": (sum(v.compliant for v in mine.values()), sum(1 for r in ref_visits.values() if r["Visit Status"] == "Compliant")),
        "expected": (sum(v.expected for v in mine.values()), sum(r["Expected Vitals"] for r in ref_visits.values())),
        "actual": (sum(v.actual for v in mine.values()), sum(r["Actual Vitals"] for r in ref_visits.values())),
        "timely": (sum(v.timely for v in mine.values()), sum(r["Timely Vitals"] for r in ref_visits.values())),
        "site_category_groups": (len(an.sites), len(ref_sites)),
    }
    out["only_in_engine"] = len(only_mine)
    out["only_in_reference"] = len(only_ref)
    out["only_in_reference_keys_sample"] = [list(k) for k in only_ref[:5]]
    out["only_in_engine_keys_sample"] = [list(k) for k in only_mine[:5]]
    cnt = out["visit_mismatch_counts"]
    samples = out["samples"]
    for k, v in mine.items():
        r = ref_visits.get(k)
        if r is None:
            continue
        cnt["compared"] += 1
        checks = {
            "site": v.site == r["Site"], "category": v.category == r["Category"],
            "interval_hours": v.interval_hours == r["Interval Hours"],
            "expected": v.expected == r["Expected Vitals"], "actual": v.actual == r["Actual Vitals"],
            "timely": v.timely == r["Timely Vitals"], "missing_late": v.missing_late == r["Missing/Late Vitals"],
            "status": v.status == r["Visit Status"],
            "los_hours": abs(v.los_hours - r["Calculated LOS Hours"]) < 1e-6,
            "ward_exact_vs_reference_display": v.ward == r["Ward_Category"],
            "ward_case_insensitive": str(v.ward).lower() == str(r["Ward_Category"]).lower(),
            "adm_no": v.adm_no == str(r["adm_no"]),
        }
        for name, ok in checks.items():
            if not ok:
                cnt["mismatch_" + name] += 1
                samples.setdefault(name, [])
                if len(samples[name]) < 3:
                    samples[name].append([v.mrno, v.visitno])
    for s in an.sites:
        r = ref_sites.get((s.site, s.category))
        if r is None:
            out["site_mismatches"].append((s.site, s.category, "missing in reference"))
            continue
        pairs = [("visits", s.visits, r["Total Unique Visits"]), ("compliant", s.compliant, r["Compliant Visits"]),
                 ("expected", s.expected, r["Expected Vitals"]), ("actual", s.actual, r["Actual Vitals"]),
                 ("timely", s.timely, r["Timely Vitals"])]
        diffs = [(n, a, b) for n, a, b in pairs if a != b]
        if abs(s.avg_los - r["Average LOS Hours"]) > 1e-6:
            diffs.append(("avg_los", s.avg_los, r["Average LOS Hours"]))
        if diffs:
            out["site_mismatches"].append((s.site, s.category, diffs))
    return out


def run_regression(db: sqlite3.Connection, ref_path: str, ref_sheet: str, year: int = 2026, month: int = 10) -> dict:
    """Run the production policy (text VisitNo retained) and the optional 'exclude' alternative for comparison."""
    _kpi, ref_sites, ref_visits = load_reference(ref_path, ref_sheet)
    prod = build_visits(db, year, month)
    report = {"production_policy": compare(prod, ref_sites, ref_visits)}
    report["production_policy"]["engine_counts"] = dict(prod.counts)
    db.execute("SAVEPOINT alt")
    try:
        alt_cfg = dataclasses.replace(DEFAULT_CONFIG, text_visitno_policy="exclude")
        alt = build_visits(db, year, month, alt_cfg)
        report["alternative_exclude_text_visitno"] = compare(alt, ref_sites, ref_visits)
    finally:
        db.execute("ROLLBACK TO alt")
        db.execute("RELEASE alt")
    return report
