"""Post-generation verification of the (still private) management workbook (engine 2.1).

Nothing the writer says is trusted: the finished file is read back with the independent streaming reader and every
mandatory property is compared with the calculation results. Any failure means the output is discarded.
"""
from __future__ import annotations

import re
import zipfile
from collections import defaultdict
from typing import Dict, List, Tuple

from app.calculations.timeutil import MS_PER_DAY
from app.excel.reader import ExcelError, discover_workbook, iter_sheet_rows, load_shared_strings, open_zip
from app.excel.report_writer import (DETAIL_FIRST_ROW, DETAIL_HEADERS, EXCEL_MAX_ROWS, NOT_AVAILABLE, NOT_VERIFIABLE, REVIEW_HEADERS,
                                     _failure_reason, repeat_visit_rows)
from app.services.analysis import Analysis

Check = Tuple[str, bool, str]


def _ms(serial) -> int:
    return int(round(serial * MS_PER_DAY))


def verify_output(out_path: str, an: Analysis, generated: List[str], row_limit: int = EXCEL_MAX_ROWS) -> List[Check]:
    chk: List[Check] = []
    try:
        return _verify(out_path, an, generated, row_limit, chk)
    except (TypeError, ValueError, KeyError, AttributeError) as exc:      # unreadable / altered cell content = verification failure
        chk.append(("Report cells are readable and well-formed (no missing cached values)", False, type(exc).__name__))
        return chk


def _verify(out_path: str, an: Analysis, generated: List[str], row_limit: int, chk: List[Check]) -> List[Check]:
    try:
        zo = zipfile.ZipFile(out_path)
    except Exception as exc:  # noqa
        return [("Output is a valid .xlsx package", False, type(exc).__name__)]
    chk.append(("Output file exists and is a valid .xlsx package", zo.testzip() is None, "%d parts" % len(zo.namelist())))
    wb = discover_workbook(out_path)
    names = [s.name for s in wb.sheets]
    chk.append(("Workbook contains exactly the report sheets (3 primary + continuation if needed + 1 supporting review); no raw source sheets",
                names == generated and len(names) >= 4 and all(s.state == "visible" for s in wb.sheets), " | ".join(names)))
    chk.append(("Sheet order: Main Compliance, Five-Parameter Sets, Patient Visit Detail, ..., Repeat Visit Review",
                len(names) >= 4 and names[0].endswith("Main Compliance") and names[1].endswith("Five-Parameter Sets") and names[2].endswith("Patient Visit Detail")
                and names[-1].endswith("Repeat Visit Review"), ""))
    avail = an.set_status == "calculated"
    frozen, no_filter, formulas = [], [], {}
    for sh in wb.sheets:
        xml = zo.read(sh.part).decode("utf-8", "replace")
        if re.search(r"<pane\b", xml):
            frozen.append(sh.name)
        if "<autoFilter" not in xml:
            no_filter.append(sh.name)
        formulas[sh.name] = len(re.findall(r"<f[ >]", xml))
    chk.append(("No worksheet has frozen panes", not frozen, ", ".join(frozen) or "none"))
    need = [n for i, n in enumerate(names) if i != 1 or avail]
    chk.append(("Every report table is filterable (autofilter present)", not [n for n in no_filter if n in need], ", ".join(no_filter) or "all"))
    chk.append(("Summary sheets use live formulas", formulas.get(names[0], 0) > 10 and (not avail or formulas.get(names[1], 0) > 10),
                "main %d, sets %d formulas" % (formulas.get(names[0], 0), formulas.get(names[1], 0))))
    charts = [n for n in zo.namelist() if re.match(r"xl/charts/chart\d+\.xml$", n)]
    want = 4 if avail else 2
    chk.append(("Charts present (2 main%s)" % (" + 2 five-parameter" if avail else ""), len(charts) >= want, "%d chart parts" % len(charts)))
    bad_refs = []
    for c in charts:
        for f in re.findall(r"<c:f>([^<]+)</c:f>", zo.read(c).decode("utf-8", "replace")):
            m = re.match(r"^'?((?:[^'!]|'')+)'?!", f.replace("&apos;", "'"))
            if not m or m.group(1).replace("''", "'") not in names:
                bad_refs.append(f)
    chk.append(("Chart references point at existing worksheets", not bad_refs, "%d bad" % len(bad_refs)))
    over = []
    for s in wb.sheets:
        if s.dimension:
            m = re.search(r"(\d+)$", s.dimension.split(":")[-1])
            if m and int(m.group(1)) > row_limit:
                over.append(s.name)
    chk.append(("No worksheet exceeds the Excel row limit", not over, "limit %s" % format(row_limit, ",")))

    errs = 0
    zf = open_zip(out_path)
    try:
        shared = load_shared_strings(zf)
        by_key = {(v.mrno, v.visitno): v for v in an.visits}
        det_sheets = [s for s in wb.sheets if s.name.endswith("Patient Visit Detail") or re.search(r"Visit Detail \d+$", s.name)]
        seen = set()
        bad = defaultdict(int)
        first_bad = []
        # aggregate by (site, category): count, hist_compliant, expected, actual, timely_complete, due, main_compliant, complete,
        #   incomplete, missing, machine, primary, disagreements, with_records, main_noncompliant
        agg: Dict[Tuple[str, str], list] = defaultdict(lambda: [0] * 15)
        rows = 0
        hdr_ok = True
        for sh in det_sheets:
            for r, cells in iter_sheet_rows(zf, sh.part, shared):
                errs += sum(1 for v in cells.values() if isinstance(v, ExcelError))
                if r == DETAIL_FIRST_ROW + 1:
                    hdr_ok = hdr_ok and [cells.get(i + 1) for i in range(len(DETAIL_HEADERS))] == DETAIL_HEADERS
                    continue
                if r <= DETAIL_FIRST_ROW + 1:
                    continue
                rows += 1
                k = (str(cells.get(1)), str(cells.get(2)))
                v = by_key.get(k)
                if v is None:
                    bad["unknown"] += 1
                    continue
                if k in seen:
                    bad["dupe"] += 1
                seen.add(k)
                w = v.win
                ok = (cells.get(4) == v.er and cells.get(5) == v.priority_raw and cells.get(6) == v.ward and cells.get(7) == v.category
                      and isinstance(cells.get(8), (int, float)) and abs(_ms(cells[8]) - v.adm_ms) <= 1
                      and isinstance(cells.get(9), (int, float)) and abs(_ms(cells[9]) - v.dis_ms) <= 1
                      and abs(cells.get(10, -1) - v.los_hours) < 1e-9 and cells.get(11) == v.interval_hours and cells.get(12) == v.expected
                      and cells.get(13) == v.actual and cells.get(23) == v.main_status and cells.get(24) == v.status
                      and cells.get(31) == _failure_reason(v))
                if not ok:
                    bad["field"] += 1
                    if len(first_bad) < 3:
                        first_bad.append("row %d of '%s'" % (r, sh.name))
                a = agg[(v.er, v.category)]
                a[0] += 1
                a[1] += v.compliant
                a[2] += v.expected
                a[3] += v.actual
                if avail and w is not None:
                    wok = (cells.get(14) == w.windows_with_records and cells.get(15) == w.complete_windows and cells.get(16) == w.timely_complete
                           and cells.get(17) == w.missing_windows and cells.get(18) == w.incomplete_windows
                           and cells.get(19) == "%d / %d" % (w.complete_windows, w.expected) and cells.get(20) == w.ratio_text
                           and cells.get(27) == w.within_30 and cells.get(34) == w.machine and cells.get(35) == w.primary and cells.get(36) == w.disagreements)
                    if w.expected:
                        wok = wok and abs(cells.get(21) - w.timely_complete / w.expected) < 1e-12 and cells.get(22) == (1 if w.timely_complete == w.expected else 0)
                    else:
                        wok = wok and cells.get(21) == "N/A" and cells.get(22) == "N/A"
                    if w.first_post_ms is not None:
                        wok = wok and abs(_ms(cells.get(25)) - w.first_post_ms) <= 1
                    if cells.get(15) != cells.get(16):
                        bad["eq"] += 1
                    if not wok:
                        bad["win"] += 1
                    a[4] += w.timely_complete
                    a[5] += w.expected > 0
                    a[6] += v.main_status == "Compliant"
                    a[14] += v.main_status == "Non-Compliant"
                    a[7] += w.complete_windows
                    a[8] += w.incomplete_windows
                    a[9] += w.missing_windows
                    a[10] += w.machine
                    a[11] += w.primary
                    a[12] += w.disagreements
                    a[13] += w.windows_with_records
                else:
                    if cells.get(15) != (NOT_VERIFIABLE if v.expected else NOT_AVAILABLE) or cells.get(23) != v.main_status:
                        bad["win"] += 1
                    a[5] += v.expected > 0
        chk.append(("Detail sheet header matches the 36 defined columns on every detail sheet", hdr_ok and bool(det_sheets), ""))
        chk.append(("Detail rows = eligible visits (one row per MRNo + VisitNo, none missing, none extra, none duplicated)",
                    rows == len(an.visits) == len(seen) and not bad["unknown"] and not bad["dupe"],
                    "%d rows, %d unique, %d eligible, %d unknown, %d duplicated" % (rows, len(seen), len(an.visits), bad["unknown"], bad["dupe"])))
        chk.append(("Every detail row matches the independent calculation (LOS, expected, actual, statuses, failure reason)", bad["field"] == 0,
                    "%d mismatches %s" % (bad["field"], first_bad) if bad["field"] else "all %d rows" % rows))
        if avail:
            chk.append(("Window columns, 'x / E' ratios, fulfilment, binary compliance and source counts match for every visit", bad["win"] == 0, "%d mismatches" % bad["win"]))
            chk.append(("Complete five-parameter windows = Timely + Complete windows on every row (by construction)", bad["eq"] == 0, "%d differences" % bad["eq"]))
        else:
            chk.append(("Window columns read 'Not Verifiable' / 'Not Available' (never zero) when a parameter source is missing", bad["win"] == 0, "%d mismatches" % bad["win"]))

        # ---------------- main sheet site table
        main = wb.sheets[0]
        thr = an.config.site_threshold_pct / 100.0
        ok1, seen1, total_vis = True, set(), None
        for r, cells in iter_sheet_rows(zf, main.part, shared):
            errs += sum(1 for v in cells.values() if isinstance(v, ExcelError))
            if cells.get(2) in ("Critical", "Non-Critical") and isinstance(cells.get(4), (int, float)):
                key = (cells[1], cells[2])
                seen1.add(key)
                a = agg.get(key)
                if not a or [cells.get(4), cells.get(7), cells.get(14), cells.get(15)] != [a[0], a[1], a[2], a[3]] or cells.get(5) != a[5] or cells.get(6) != a[0] - a[5]:
                    ok1 = False
                elif avail:
                    if [cells.get(9), cells.get(10), cells.get(16)] != [a[6], a[14], a[4]]:
                        ok1 = False
                    if a[5]:
                        pct = a[6] / a[5]
                        if not isinstance(cells.get(11), (int, float)) or abs(cells[11] - pct) > 1e-12 or cells.get(12) != ("Compliant" if pct >= thr else "Non-Compliant"):
                            ok1 = False
                    elif cells.get(11) != "N/A" or cells.get(12) != "Not Due":
                        ok1 = False
                else:
                    if cells.get(11) != NOT_VERIFIABLE:
                        ok1 = False
            if cells.get(1) == "TOTAL":
                total_vis = cells.get(4)
        chk.append(("Main site table matches the detail rows exactly (visits, due, historical, main compliant/non-compliant, %, threshold status, expected, windows)",
                    ok1 and seen1 == set(agg), "%d Site+Category groups" % len(seen1)))
        chk.append(("Main total equals eligible visits", total_vis == len(an.visits), "%s vs %d" % (total_vis, len(an.visits))))

        # ---------------- five-parameter sheet
        setsh = wb.sheets[1]
        if avail:
            ok2, n2 = True, 0
            for r, cells in iter_sheet_rows(zf, setsh.part, shared):
                errs += sum(1 for v in cells.values() if isinstance(v, ExcelError))
                if cells.get(2) in ("Critical", "Non-Critical") and isinstance(cells.get(4), (int, float)):
                    a = agg.get((cells[1], cells[2]))
                    n2 += 1
                    if not a or [cells.get(4), cells.get(5), cells.get(6), cells.get(7), cells.get(8), cells.get(9), cells.get(10), cells.get(11), cells.get(12), cells.get(13), cells.get(14), cells.get(15)] != \
                            [a[5], a[2], a[3], a[13], a[7], a[4], a[8], a[9], a[10], a[11], a[12], a[6]]:
                        ok2 = False
                    elif a[5]:
                        if abs(cells.get(16) - a[6] / a[5]) > 1e-12:
                            ok2 = False
                    elif cells.get(16) != "N/A":
                        ok2 = False
            chk.append(("Five-parameter site table matches the detail rows exactly", ok2 and n2 == len(agg), "%d groups" % n2))
        else:
            txt = [v for r, cells in iter_sheet_rows(zf, setsh.part, shared) for v in cells.values() if isinstance(v, str) and NOT_VERIFIABLE in v]
            numeric_site = any(isinstance(c.get(4), (int, float)) and c.get(2) in ("Critical", "Non-Critical") for _r, c in iter_sheet_rows(zf, setsh.part, shared))
            chk.append(("Five-parameter sheet states 'Not Verifiable' and shows no numeric table", bool(txt) and not numeric_site, ""))

        # ---------------- repeat visit review
        rev = wb.sheets[-1]
        want = [(m, v.visitno) for m, _n, _d, nc in repeat_visit_rows(an) for v in nc]
        got = []
        for r, cells in iter_sheet_rows(zf, rev.part, shared):
            errs += sum(1 for v in cells.values() if isinstance(v, ExcelError))
            if r > DETAIL_FIRST_ROW and cells.get(7) is not None:
                got.append((str(cells.get(1)), str(cells.get(7))))
        chk.append(("Repeat-visit review lists exactly the Non-Compliant due visits of patients with >= 2 such visits", sorted(got) == sorted(want), "%d rows" % len(got)))
    finally:
        zf.close()
    chk.append(("No Excel error values (#N/A, #DIV/0! ...) in any report cell", errs == 0, "%d error cells" % errs))
    return chk
