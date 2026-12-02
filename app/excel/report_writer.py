"""Management workbook writer (engine 2.1): standalone, three primary sheets per month + one optional supporting sheet.

1. "<Month> Main Compliance"       Monitoring and Main Compliance Summary: KPIs, Site + Category table, 2 charts, methodology
2. "<Month> Five-Parameter Sets"   window-level five-parameter results per Site + Category (or an explicit Not Verifiable notice)
3. "<Month> Patient Visit Detail"  one row per eligible MRNo + VisitNo (continues on "<Month> Visit Detail N" before Excel's row limit)
(+) "<Month> Repeat Visit Review"  supporting sheet: patients with two or more Non-Compliant due visits

No raw source sheets, no frozen panes, autofilter on every table, summary values are live formulas with cached results,
all text through write_string (no formula injection), full-precision numbers (display formats only round).
"""
from __future__ import annotations

import calendar
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import xlsxwriter

from app.calculations.timeutil import ms_to_serial as _ms_to_serial
from app.calculations.windows import METHOD_NAME, METHOD_VERSION
from app.config import CONFIG_VERSION, ENGINE_VERSION, METHOD_HISTORICAL, READING_COLUMNS
from app.services.analysis import Analysis

NAVY, BLUE, TEAL, LGRAY, GREEN, RED, AMBER = "#1F3864", "#2E75B6", "#1B7F8C", "#F2F2F2", "#C6EFCE", "#FFC7CE", "#FFEB9C"
FONT = "Arial"
DT_FMT = "yyyy-mm-dd hh:mm:ss"
EXCEL_MAX_ROWS = 1_048_576
NOT_AVAILABLE = "Not Available"
NOT_VERIFIABLE = "Not Verifiable"

SITE_HEADERS = ["Site", "Category", "Interval Hours", "Total Unique Visits", "Due Visits (Expected >= 1)", "Not Due Visits",
                "Historical Compliant Visits", "Historical Compliance %", "Main Compliant Due Visits", "Main Non-Compliant Due Visits",
                "Main Compliance %", "Main Status (50% threshold)", "Average LOS Hours", "Expected Checks", "Actual Vital Records",
                "Timely + Complete Windows", "Window Fulfilment % (T / E)", "Calculation Notes"]
SET_SITE_HEADERS = ["Site", "Category", "Interval Hours", "Due Visits", "Expected Required Windows", "Actual Vital Records",
                    "Windows With Records", "Complete Five-Parameter Windows", "Timely + Complete Windows", "Incomplete Windows",
                    "Missing Windows", "Machine-Preferred Readings", "Primary Fallback Readings", "Primary / Machine Disagreements",
                    "Main Compliant Due Visits", "Main Compliance %", "Status (50% threshold)", "Notes"]
DETAIL_HEADERS = ["MRNo", "VisitNo", "adm_no", "ER / Site", "Priority", "Ward_Category", "Category", "AdmissionTime", "DISCHARGE_DATE",
                  "Calculated LOS Hours", "Interval Hours", "Expected Checks", "Actual Vital Records", "Monitoring Windows With Records",
                  "Complete Five-Parameter Windows", "Timely + Complete Windows", "Missing Required Windows", "Incomplete Required Windows",
                  "Complete / Expected", "Main Timely + Complete / Expected", "Main Fulfilment %", "Main Patient Compliance %",
                  "Main Patient Status", "Historical Monitoring Status", "First Post-Admission Vital Time", "First Vital Delay Minutes",
                  "Initial Assessment Within 30 Minutes", "Machine Source Used", "Primary Fallback Used", "Source Disagreement Flag",
                  "Failure Reason", "Calculation Notes", "Priority (Normalized)", "Machine Readings (n)", "Primary Fallback Readings (n)",
                  "Source Disagreements (n)"]
REVIEW_HEADERS = ["MRNo", "Total Eligible Visits", "Due Visits", "Non-Compliant Due Visits", "Compliant Due Visits", "Non-Compliance Frequency",
                  "VisitNo", "ER / Site", "Expected Checks", "Timely + Complete Windows", "Main Patient Status", "Failure Reason"]
DETAIL_FIRST_ROW = 4            # 0-based header row of the detail / review tables
D = {h: i + 1 for i, h in enumerate(DETAIL_HEADERS)}      # 1-based detail column index by header


class _Cancelled(Exception):
    pass


@dataclass
class ReportMeta:
    month_name: str
    year: int
    source_file: str
    generated_at: datetime
    sheets_used: List[str]
    sheets_excluded: List[str]
    sheet_notes: List[str]
    schema_notes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    monitoring_sheet_name: str = ""
    set_sheet_name: str = ""
    detail_sheet_name: str = ""
    review_sheet_name: str = ""
    row_limit: int = EXCEL_MAX_ROWS
    date_system: str = "1900"
    cancel_check: object = None
    generated_sheets: List[str] = field(default_factory=list)
    overflow_notes: List[str] = field(default_factory=list)
    policy_notes: List[str] = field(default_factory=list)
    set_unavailable_reason: str = ""
    file_sha256: str = ""


def sheet_names(month: int) -> Tuple[str, str, str]:
    mn = calendar.month_name[month]
    return "%s Main Compliance" % mn, "%s Five-Parameter Sets" % mn, "%s Patient Visit Detail" % mn


def review_sheet_name(month: int) -> str:
    return "%s Repeat Visit Review" % calendar.month_name[month]


def continuation_name(month: int, n: int) -> str:
    return ("%s Visit Detail %d" % (calendar.month_name[month], n))[:31]


def generated_name_pattern(month: int):
    mn = re.escape(calendar.month_name[month])
    names = ["Main Compliance", "Five-Parameter Sets", "Patient Visit Detail", "Repeat Visit Review", "Monitoring Compliance", "Vital Set Compliance"]
    return re.compile(r"^(%s|%s Visit Detail \d+)$" % ("|".join("%s %s" % (mn, n) for n in names), mn))


def ms_to_serial(ms: int, meta=None) -> float:
    return _ms_to_serial(ms, "1900")          # the management workbook is a new file: always the 1900 system


def detail_capacity(row_limit: int) -> int:
    return row_limit - (DETAIL_FIRST_ROW + 1)


def detail_sheet_count(n_visits: int, row_limit: int = EXCEL_MAX_ROWS) -> int:
    return max(1, -(-n_visits // detail_capacity(row_limit)))


class _Fmt:
    def __init__(self, wb):
        def f(**kw):
            base = {"font_name": FONT, "font_size": 10, "valign": "vcenter"}
            base.update(kw)
            return wb.add_format(base)
        self.title = f(bold=True, font_size=18, font_color="white", bg_color=NAVY, align="left", indent=1)
        self.subtitle = f(italic=True, font_size=9, font_color="white", bg_color=TEAL, align="left", indent=1)
        self.kpi_label = f(bold=True, font_size=9, font_color="white", bg_color=BLUE, align="center")
        self.kpi_int = f(bold=True, font_size=20, font_color=NAVY, bg_color=LGRAY, align="center", num_format="#,##0")
        self.kpi_dec = f(bold=True, font_size=20, font_color=NAVY, bg_color=LGRAY, align="center", num_format="0.00")
        self.kpi_pct = f(bold=True, font_size=20, font_color=NAVY, bg_color=LGRAY, align="center", num_format="0.0%")
        self.section = f(bold=True, font_size=12, font_color="white", bg_color=NAVY, indent=1)
        self.th = f(bold=True, font_color="white", bg_color=BLUE, align="center", text_wrap=True, border=1, border_color="#BFBFBF")
        self.th_teal = f(bold=True, font_color="white", bg_color=TEAL, align="center", text_wrap=True, border=1, border_color="#BFBFBF")
        b = dict(border=1, border_color="#D9D9D9")
        self.txt = f(**b)
        self.txt_c = f(align="center", **b)
        self.wrap = f(text_wrap=True, valign="top", **b)
        self.wrap_bold = f(text_wrap=True, valign="top", bold=True, bg_color=LGRAY, **b)
        self.int = f(num_format="#,##0", **b)
        self.dec = f(num_format="#,##0.00", **b)
        self.pct = f(num_format="0.0%", **b)
        self.dt = f(num_format=DT_FMT, align="center", **b)
        self.total_txt = f(bold=True, bg_color=LGRAY, top=2, **{k: v for k, v in b.items()})
        self.total_int = f(bold=True, bg_color=LGRAY, num_format="#,##0", **b)
        self.total_dec = f(bold=True, bg_color=LGRAY, num_format="#,##0.00", **b)
        self.total_pct = f(bold=True, bg_color=LGRAY, num_format="0.0%", **b)
        self.good = wb.add_format({"bg_color": GREEN, "font_color": "#006100"})
        self.bad = wb.add_format({"bg_color": RED, "font_color": "#9C0006"})
        self.warn = wb.add_format({"bg_color": AMBER, "font_color": "#9C5700"})
        self.grey = wb.add_format({"bg_color": "#D9D9D9", "font_color": "#404040"})
        self.banner_warn = f(bold=True, font_size=12, font_color="#9C5700", bg_color=AMBER, text_wrap=True, indent=1, border=1)
        self.banner_ok = f(bold=True, font_size=11, font_color="#006100", bg_color=GREEN, text_wrap=True, indent=1, border=1)
        self.banner_bad = f(bold=True, font_size=11, font_color="#9C0006", bg_color=RED, text_wrap=True, indent=1, border=1)
        self.link = f(font_color=BLUE, underline=1, font_size=9)
        self.small = f(font_size=9, italic=True, font_color="#595959")


def _height(text: str, chars_per_line: int) -> float:
    lines = max(1, math.ceil(len(text) / max(1, chars_per_line)))
    return max(15.0, 13.0 * lines + 3)


def _status_cf(ws, rng, F: "_Fmt"):
    for val, fm in (("Compliant", F.good), ("Non-Compliant", F.bad), ("Not Due", F.grey), ("Not Verifiable", F.warn),
                    ("Needs Review", F.warn), ("Not Applicable", F.grey), ("Not Available", F.warn)):
        ws.conditional_format(rng, {"type": "cell", "criteria": "==", "value": '"%s"' % val, "format": fm})


def _validation_rows(an: Analysis, meta: ReportMeta) -> List[Tuple[str, object]]:
    c = an.counts
    rows: List[Tuple[str, object]] = [
        ("Total raw rows scanned", c["rows_scanned_total"]),
        ("Raw rows skipped as duplicate worksheet records", c["rows_duplicate_sheet_records"]),
        ("Embedded repeated header rows ignored", c["rows_embedded_header"]),
        ("Distinct visit identifiers scanned (valid MRNo + VisitNo)", c["visits_scanned"]),
        ("Rows with non-numeric text VisitNo - retained exactly as in the source", c["rows_text_visitno"]),
        ("Eligible visits with text VisitNo (scored; flagged)", c["visits_text_visitno_eligible"]),
        ("Distinct visits affected by invalid VisitNo (excluded)", c["visits_invalid_visitno"]),
        ("Priority 3 rows excluded", c["rows_priority3_excluded"]),
        ("Priority 3 visits excluded (all rows Priority 3)", c["visits_priority3_excluded"]),
        ("Visits with both Priority 3 and Priority 1/2 rows (Priority 3 rows dropped)", c["visits_with_mixed_priority3_rows"]),
        ("Visits excluded - unrecognised Priority value", c["visits_excluded_unknown_priority"]),
        ("Visits excluded - invalid Ward_Category", c["visits_excluded_invalid_ward"]),
        ("Visits excluded - missing discharge (pending / unscorable)", c["visits_excluded_missing_discharge"]),
        ("Visits excluded - invalid discharge timestamp", c["visits_excluded_invalid_discharge"]),
        ("Visits excluded - invalid / missing AdmissionTime", c["visits_excluded_invalid_admission"]),
        ("Visits excluded - negative LOS", c["visits_excluded_negative_los"]),
        ("Visits excluded - conflicting site / admission / discharge / priority / adm_no", c["visits_excluded_conflicting_metadata"]),
        ("Visits excluded - site columns disagree", c["visits_excluded_site_column_conflict"]),
        ("Visits excluded - missing site", c["visits_excluded_invalid_site"]),
        ("Visits admitted outside the reporting period / cutoff", c["visits_outside_reporting_period"]),
        ("Raw VitalTime values invalid (not a date serial and not NULL)", c["rows_invalid_vitaltime"]),
        ("Raw rows with NULL / blank VitalTime (not counted as actual vitals)", c["rows_missing_vitaltime"]),
        ("Eligible visits", c["visits_eligible"]),
        ("  Eligible Critical visits", c["visits_eligible_critical"]),
        ("  Eligible Non-Critical visits", c["visits_eligible_non_critical"]),
        ("  Due visits (expected checks >= 1)", c["visits_with_expected"]),
        ("  Not Due visits (expected checks = 0)", c["visits_zero_expected"]),
        ("Historical monitoring: compliant visits", c["visits_compliant"]),
        ("Historical monitoring: non-compliant visits", c["visits_non_compliant"]),
    ]
    if an.set_status == "calculated":
        rows += [("Main: compliant due visits", c["main_compliant_visits"]), ("Main: non-compliant due visits", c["main_non_compliant_visits"]),
                 ("Window rows: admission-time records (initial assessment, not a scheduled check)", c["window_admission_records"]),
                 ("Window rows: records in the final partial interval (no due check)", c["window_fragment_records"]),
                 ("Window rows: records outside the stay", c["window_outside_records"]),
                 ("Rows without any valid mandatory parameter (e.g. glucose-only)", c["window_rows_without_required_parameter"]),
                 ("Visits whose first VitalOrder is greater than 1 (possible sequence gap; windows not shifted)", c["visits_vitalorder_sequence_gap"])]
    else:
        rows.append(("Five-parameter data", NOT_VERIFIABLE + (" - " + meta.set_unavailable_reason if meta.set_unavailable_reason else "")))
    return rows


def methodology_rows(an: Analysis, meta: ReportMeta, report: str) -> List[Tuple[str, str]]:
    cfg = an.config
    start = datetime(an.year, an.month, 1)
    last = calendar.monthrange(an.year, an.month)[1]
    scope = "%s 00:00:00 to %s 23:59:59.999, based on raw AdmissionTime." % (start.strftime("%Y-%m-%d"), datetime(an.year, an.month, last).strftime("%Y-%m-%d"))
    if an.cutoff_ms is not None:
        from app.calculations.timeutil import ms_to_datetime
        scope += " Partial month: reporting cutoff %s." % ms_to_datetime(an.cutoff_ms).strftime("%Y-%m-%d %H:%M")
    scope += " A visit belongs to its admission month; it is never split at a month boundary and LOS is never truncated."
    rows = [
        ("Reporting period", scope),
        ("Source worksheets used", "; ".join(meta.sheets_used) or "none"),
        ("Source worksheets with no retained records", "; ".join(meta.sheets_excluded) or "none"),
        ("Duplicate-sheet handling", " ".join(meta.sheet_notes) or "Single raw worksheet."),
        ("Source mapping applied", " | ".join(meta.schema_notes) or "All headers matched exactly."),
        ("Approved exclusion policies", " | ".join(meta.policy_notes) or "None."),
        ("Main methodology", "%s (calculation version %s). Engine %s, configuration %s." % (METHOD_NAME, METHOD_VERSION, ENGINE_VERSION, CONFIG_VERSION)),
        ("Historical methodology", "%s: gap-based, unchanged, reported separately for comparability. It is NOT the main metric." % METHOD_HISTORICAL),
        ("Unique visit", "MRNo + VisitNo. A different VisitNo is a separate visit. adm_no is displayed, not part of the key."),
        ("Priority", "P1/P2/P3, 1/2/3 and text numbers are normalised; the original value is displayed. Priority 3 is excluded. An unrecognised Priority is never defaulted. Priority does not decide Critical / Non-Critical."),
        ("Ward classification", "A ward containing '%s' (case-insensitive) is Non-Critical; every other valid ward is Critical. NULL / 0 / blank ward excludes the visit." % cfg.non_critical_keyword),
        ("Monitoring intervals", "Critical %d minutes; Non-Critical %d minutes. Source AllowedMinutes is ignored." % (cfg.critical_interval_minutes, cfg.non_critical_interval_minutes)),
        ("Independent LOS and expected checks", "LOS = DISCHARGE_DATE - AdmissionTime (exact milliseconds). Expected Checks E = FLOOR(LOS / interval) per visit; MaxVitalOrder and average LOS are never used."),
        ("Required window k", "(Admission + (k-1) x interval, Admission + k x interval], k = 1..E. Windows are anchored to admission: a missing or late first vital never shifts them. A reading exactly on a deadline belongs to the window ending there. A reading at admission is an Initial Assessment, not a scheduled check. The final partial fragment creates no due check (FLOOR); readings inside it are counted separately and credited to no window."),
        ("Five mandatory parameters", "HRate, RRate, Temp, Saturation, BloodPressure (systolic AND diastolic > 0). BloodSugar / RBS is never counted and never substitutes a missing parameter. Blank, zero, negative and malformed values are invalid; no normal ranges are applied."),
        ("Machine-first source selection", "For each parameter of each row a valid machine (_M) reading is selected first; otherwise a valid primary value; otherwise Missing. If both are valid and differ the machine value is used and a disagreement is counted. Values are never averaged or overwritten; a parameter counts once. This is a reporting policy, not a statement that machine values are error-free. Cell colours are never used."),
        ("Window completeness", "Union of the distinct valid parameters of all rows inside the window (same visit, same window). Repeated measurements never exceed one; same-timestamp rows are combined, not treated as conflicts. Set Completion Time = timestamp at which the fifth distinct parameter became available. Readings from other windows never repair a window."),
        ("Reporting convention - limitation", "The source has no trusted clinical encounter identifier, so combining rows inside a window is a window-based REPORTING CONVENTION, not proof that all readings came from one assessment. No extra maximum time spread is imposed."),
        ("Timely + Complete windows (T)", "Windows completed with all five parameters by their deadline. Because rows are assigned to windows by deadline, Complete five-parameter windows = Timely + Complete windows by construction; both columns are kept for a future approved policy."),
        ("Main fulfilment and patient status", "Fulfilment = T / E (e.g. 8 / 17 = 47.06%). Patient: Compliant only if T = E, otherwise Non-Compliant (all-or-nothing, 100% / 0%). E = 0: Not Due, fulfilment N/A, excluded from the main denominator."),
        ("Main site compliance %", "Main compliant due visits / due visits (E >= 1) for each Site + Category; threshold %.0f%%. It is NOT timely readings / expected readings." % cfg.site_threshold_pct),
        ("Historical vs main - why results differ", "Historical monitoring tests gaps between recorded vitals (record-count based, zero-expected visits treated as compliant); the main method tests whether each admission-anchored window holds all five parameters. The same visit can be compliant under one and non-compliant under the other; the two percentages are not directly comparable and the October baseline is not overwritten."),
        ("Supplementary indicator", "'Initial Assessment Within 30 Minutes' (first post-admission vital within 30 minutes of admission) is diagnostic only: not a requirement, not a grace period, and the schedule is not shifted."),
        ("VitalOrder", "Not required. A first VitalOrder above 1 is flagged for source review; windows are not shifted and VitalOrder never replaces the expected-check calculation."),
        ("Source columns ignored in calculation", "GapMeasuredFrom, GapMinutes, AllowedMinutes, IsLastSet, RowResult, ComplianceCheck, VITAL_COMPLIANCE_VISIT, LOS, MinsToDischarge, MaxVitalOrder, CheckType, BloodSugar and all _M glucose fields."),
        ("Source file checksum (SHA-256)", meta.file_sha256 or "n/a"),
        ("Report generated", meta.generated_at.strftime("%Y-%m-%d %H:%M:%S") + " (local computer time)"),
    ]
    return rows


def _title_block(ws, F, title, subtitle, ncols):
    ws.set_row(0, 30)
    ws.merge_range(0, 0, 0, ncols - 1, title, F.title)
    ws.merge_range(1, 0, 1, ncols - 1, subtitle, F.subtitle)


def _tiles(ws, F, row, tiles):
    ws.set_row(row, 18)
    ws.set_row(row + 1, 34)
    for label, c0, c1, _f, _v, _fmt in tiles:
        ws.merge_range(row, c0, row, c1, label, F.kpi_label)
    for _l, c0, c1, formula, val, fmt in tiles:
        ws.merge_range(row + 1, c0, row + 1, c1, "", fmt)
        ws.write_formula(row + 1, c0, formula, fmt, val)


def _notes_block(ws, F, r, title, rows, ncols):
    ws.set_row(r, 22)
    ws.merge_range(r, 0, r, ncols - 1, title, F.section)
    r += 1
    for k, v in rows:
        txt = v if isinstance(v, str) else format(v, ",") if isinstance(v, int) else str(v)
        ws.set_row(r, _height(txt, 120))
        ws.merge_range(r, 0, r, 2, k, F.wrap_bold)
        ws.merge_range(r, 3, r, ncols - 1, txt, F.wrap)
        r += 1
    return r + 1


def _col(n: int) -> str:
    """0-based column index -> Excel letters."""
    s = ""
    n += 1
    while n:
        n, rem = divmod(n - 1, 26)
        s = chr(65 + rem) + s
    return s


# ----------------------------------------------------------------------------------------------------------------------
def write_main_sheet(wb, ws, F, an: Analysis, meta: ReportMeta) -> None:
    ws.hide_gridlines(2)
    ws.set_zoom(90)
    for i, w in enumerate([13, 14, 11, 13, 14, 11, 14, 13, 14, 15, 13, 17, 12, 12, 13, 14, 14, 52]):
        ws.set_column(i, i, w)
    ws.set_column(18, 18, 3)
    ws.set_column(19, 19, 24)
    ws.set_column(20, 23, 14)
    cfg = an.config
    ok = an.set_status == "calculated"
    sub = ("Main = %s %s  \u2022  Historical monitoring reported separately  \u2022  Critical %dh / Non-Critical %dh  \u2022  Site threshold %.0f%%  \u2022  Denominator = due visits only"
           % (METHOD_NAME.split(" Compliance")[0], METHOD_VERSION, cfg.critical_interval_minutes // 60, cfg.non_critical_interval_minutes // 60, cfg.site_threshold_pct))
    _title_block(ws, F, "%s %d  |  MONITORING AND MAIN COMPLIANCE SUMMARY" % (meta.month_name.upper(), meta.year), sub, 18)
    ws.write_string(2, 0, "Source file: %s    |    Generated %s    |    Engine %s / config %s" % (
        meta.source_file, meta.generated_at.strftime("%Y-%m-%d %H:%M"), ENGINE_VERSION, CONFIG_VERSION), F.small)
    G = len(an.sites)
    hdr = 12
    first, last = hdr + 2, hdr + 1 + G
    total_r = hdr + 1 + G
    xt = total_r + 1
    tv = an.total_visits
    S = an.sites
    due = sum(s.due_visits for s in S)
    hist = an.total_compliant
    mc = sum(s.main_compliant for s in S)
    mn = sum(s.main_noncompliant for s in S)
    tot_exp, tot_act, tot_t = sum(s.expected for s in S), sum(s.actual for s in S), sum(s.timely_complete for s in S)
    avg = sum(v.los_hours for v in an.visits) / tv if tv else 0
    mpct = (mc / due) if (ok and due) else (NOT_VERIFIABLE if not ok else "N/A")
    _tiles(ws, F, 3, [("ELIGIBLE UNIQUE VISITS", 0, 3, "=D%d" % xt, tv, F.kpi_int), ("VISITS WITH CHECKS DUE", 4, 7, "=E%d" % xt, due, F.kpi_int),
                      ("NOT DUE VISITS", 8, 11, "=F%d" % xt, tv - due, F.kpi_int), ("MAIN COMPLIANCE (DUE VISITS)", 12, 17, "=K%d" % xt, mpct, F.kpi_pct)])
    _tiles(ws, F, 6, [("MAIN COMPLIANT DUE VISITS", 0, 3, "=I%d" % xt, mc if ok else NOT_VERIFIABLE, F.kpi_int),
                      ("MAIN NON-COMPLIANT DUE VISITS", 4, 7, "=J%d" % xt, mn if ok else NOT_VERIFIABLE, F.kpi_int),
                      ("HISTORICAL COMPLIANT VISITS", 8, 11, "=G%d" % xt, hist, F.kpi_int), ("AVERAGE LOS (HOURS)", 12, 17, "=M%d" % xt, avg, F.kpi_dec)])
    ws.write_string(9, 0, "Main windows fulfilled: %s timely + complete windows of %s expected checks%s. Historical and Main use different methods and denominators and are not directly comparable."
                    % (format(tot_t, ",") if ok else NOT_VERIFIABLE, format(tot_exp, ","), " (%.2f%%)" % (100.0 * tot_t / tot_exp) if ok and tot_exp else ""), F.small)
    ws.write_string(10, 0, "Threshold: %.0f%% of due visits must be fully compliant (every required window complete). Patient compliance is all-or-nothing." % cfg.site_threshold_pct, F.small)
    ws.set_row(11, 22)
    ws.merge_range(11, 0, 11, 17, "SITE + CATEGORY COMPARISON", F.section)
    ws.set_row(hdr, 44)
    for i, h in enumerate(SITE_HEADERS):
        ws.write_string(hdr, i, h, F.th)
    for i, h in enumerate(["Site | Category", "Main Compliance %", "Threshold", "Compliant Due Visits", "Non-Compliant Due Visits"]):
        ws.write_string(hdr, 19 + i, h, F.th_teal)
    thr = cfg.site_threshold_pct / 100.0
    ws.write_string(hdr - 1, 19, "Chart data (linked by formula)", F.small)
    for k, s in enumerate(S):
        r = hdr + 1 + k
        x = r + 1
        pct = (s.main_compliant / s.due_visits) if (ok and s.due_visits) else None
        ws.write_string(r, 0, s.site, F.txt)
        ws.write_string(r, 1, s.category, F.txt)
        ws.write_number(r, 2, s.interval_hours, F.txt_c)
        ws.write_number(r, 3, s.visits, F.int)
        ws.write_number(r, 4, s.due_visits, F.int)
        ws.write_formula(r, 5, "=D%d-E%d" % (x, x), F.int, s.visits - s.due_visits)
        ws.write_number(r, 6, s.compliant, F.int)
        ws.write_formula(r, 7, "=IFERROR(G%d/D%d,0)" % (x, x), F.pct, s.compliant / s.visits if s.visits else 0)
        if ok:
            ws.write_number(r, 8, s.main_compliant, F.int)
            ws.write_number(r, 9, s.main_noncompliant, F.int)
            ws.write_formula(r, 10, '=IF(E%d=0,"N/A",I%d/E%d)' % (x, x, x), F.pct, pct if pct is not None else "N/A")
            ws.write_formula(r, 11, '=IF(E%d=0,"Not Due",IF(K%d>=%s,"Compliant","Non-Compliant"))' % (x, x, repr(thr)), F.txt_c,
                             "Not Due" if pct is None else ("Compliant" if pct >= thr else "Non-Compliant"))
            ws.write_number(r, 15, s.timely_complete, F.int)
            ws.write_formula(r, 16, '=IF(N%d=0,"N/A",P%d/N%d)' % (x, x, x), F.pct, (s.timely_complete / s.expected) if s.expected else "N/A")
        else:
            for col in (8, 9, 10, 15, 16):
                ws.write_string(r, col, NOT_VERIFIABLE, F.txt_c)
            ws.write_string(r, 11, NOT_VERIFIABLE if s.due_visits else "Not Due", F.txt_c)
        ws.write_number(r, 12, s.avg_los, F.dec)
        ws.write_number(r, 13, s.expected, F.int)
        ws.write_number(r, 14, s.actual, F.int)
        ws.write_string(r, 17, "Main: all-or-nothing per due visit. Historical: gap-based, unchanged." if ok else "Main metric needs all five parameter sources: " + (meta.set_unavailable_reason or "unavailable"), F.txt)
        ws.write_formula(r, 19, '=A%d&" | "&B%d' % (x, x), F.txt, "%s | %s" % (s.site, s.category))
        ws.write_formula(r, 20, "=IF(ISNUMBER(K%d),K%d,0)" % (x, x), F.pct, pct if pct is not None else 0)
        ws.write_number(r, 21, thr, F.pct)
        ws.write_formula(r, 22, "=IF(ISNUMBER(I%d),I%d,0)" % (x, x), F.int, s.main_compliant if ok else 0)
        ws.write_formula(r, 23, "=IF(ISNUMBER(J%d),J%d,0)" % (x, x), F.int, s.main_noncompliant if ok else 0)
    r = total_r
    ws.write_string(r, 0, "TOTAL", F.total_txt)
    ws.write_string(r, 1, "All groups", F.total_txt)
    ws.write_string(r, 2, "", F.total_txt)
    sums = [(3, tv), (4, due), (6, hist), (13, tot_exp), (14, tot_act)]
    if ok:
        sums += [(8, mc), (9, mn), (15, tot_t)]
    for col, val in sums:
        L = _col(col)
        ws.write_formula(r, col, "=SUM(%s%d:%s%d)" % (L, first, L, last), F.total_int, val)
    ws.write_formula(r, 5, "=D%d-E%d" % (xt, xt), F.total_int, tv - due)
    ws.write_formula(r, 7, "=IFERROR(G%d/D%d,0)" % (xt, xt), F.total_pct, hist / tv if tv else 0)
    ws.write_formula(r, 12, "=IFERROR(SUMPRODUCT(D%d:D%d,M%d:M%d)/D%d,0)" % (first, last, first, last, xt), F.total_dec, avg)
    if ok:
        ws.write_formula(r, 10, '=IF(E%d=0,"N/A",I%d/E%d)' % (xt, xt, xt), F.total_pct, mc / due if due else "N/A")
        ws.write_formula(r, 11, '=IF(E%d=0,"Not Due",IF(K%d>=%s,"Compliant","Non-Compliant"))' % (xt, xt, repr(thr)), F.total_txt,
                         "Not Due" if not due else ("Compliant" if mc / due >= thr else "Non-Compliant"))
        ws.write_formula(r, 16, '=IF(N%d=0,"N/A",P%d/N%d)' % (xt, xt, xt), F.total_pct, tot_t / tot_exp if tot_exp else "N/A")
    else:
        for col in (10, 11, 16):
            ws.write_string(r, col, NOT_VERIFIABLE, F.total_txt)
    ws.write_string(r, 17, "Overall = visit-weighted; Not Due visits excluded from the main denominator", F.total_txt)
    ws.autofilter(hdr, 0, hdr + G, 17)
    _status_cf(ws, "L%d:L%d" % (first, xt), F)
    sheet = ws.get_name()
    cr = total_r + 3
    ch1 = wb.add_chart({"type": "column"})
    ch1.add_series({"name": "Main compliance %", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 20, hdr + G, 20],
                    "fill": {"color": BLUE}, "data_labels": {"value": True, "num_format": "0%"}})
    line = wb.add_chart({"type": "line"})
    line.add_series({"name": "Threshold", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 21, hdr + G, 21],
                     "line": {"color": "#C00000", "dash_type": "dash", "width": 2}})
    ch1.combine(line)
    ch1.set_title({"name": "Main compliance % of due visits by Site + Category"})
    ch1.set_y_axis({"min": 0, "max": 1, "num_format": "0%"})
    ch1.set_x_axis({"num_font": {"rotation": -45}})
    ch1.set_legend({"position": "bottom"})
    ch1.set_size({"width": 760, "height": 340})
    ws.insert_chart(cr, 0, ch1)
    ch2 = wb.add_chart({"type": "column", "subtype": "stacked"})
    ch2.add_series({"name": "Compliant due visits", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 22, hdr + G, 22], "fill": {"color": "#70AD47"}})
    ch2.add_series({"name": "Non-Compliant due visits", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 23, hdr + G, 23], "fill": {"color": "#C00000"}})
    ch2.set_title({"name": "Compliant vs Non-Compliant due visits"})
    ch2.set_x_axis({"num_font": {"rotation": -45}})
    ch2.set_legend({"position": "bottom"})
    ch2.set_size({"width": 760, "height": 340})
    ws.insert_chart(cr, 9, ch2, {"x_offset": 40})
    r = cr + 19
    r = _notes_block(ws, F, r, "METHODOLOGY AND CALCULATION NOTES", methodology_rows(an, meta, "main"), 18)
    r = _notes_block(ws, F, r, "SOURCE RECONCILIATION AND VALIDATION COUNTS", _validation_rows(an, meta), 18)
    if meta.warnings:
        _notes_block(ws, F, r, "WARNINGS", [("Warning %d" % (i + 1), w) for i, w in enumerate(meta.warnings)], 18)


def write_set_sheet(wb, ws, F, an: Analysis, meta: ReportMeta) -> None:
    ws.hide_gridlines(2)
    ws.set_zoom(90)
    for i, w in enumerate([13, 14, 11, 11, 13, 13, 13, 15, 14, 13, 12, 14, 14, 15, 14, 13, 15, 48]):
        ws.set_column(i, i, w)
    ws.set_column(18, 18, 3)
    ws.set_column(19, 19, 24)
    ws.set_column(20, 23, 14)
    sub = "Five distinct parameters per admission-anchored window  \u2022  Machine-first with primary fallback  \u2022  BloodSugar / RBS excluded"
    _title_block(ws, F, "%s %d  |  FIVE-PARAMETER SET COMPLIANCE" % (meta.month_name.upper(), meta.year), sub, 18)
    ws.write_string(2, 0, "Source file: %s    |    Generated %s    |    Engine %s / config %s" % (
        meta.source_file, meta.generated_at.strftime("%Y-%m-%d %H:%M"), ENGINE_VERSION, CONFIG_VERSION), F.small)
    if an.set_status != "calculated":
        ws.set_row(4, 60)
        ws.merge_range(4, 0, 4, 17, "Five-Parameter Set Compliance \u2014 %s: %s" % (NOT_VERIFIABLE, meta.set_unavailable_reason or
                       "a mandatory parameter has no primary or machine source column."), F.banner_warn)
        reqs = [("Mandatory parameters", ", ".join(READING_COLUMNS) + " (a primary and/or machine _M column is needed for each)"),
                ("What is available", "Historical monitoring compliance and the patient visit detail are complete and unaffected."),
                ("How to enable", "Use an export containing every mandatory parameter. Ignoring a mandatory parameter is not permitted; BloodSugar cannot substitute for it.")]
        r = _notes_block(ws, F, 6, "WHY THE MAIN COMPLIANCE CANNOT BE VERIFIED", reqs, 18)
        _notes_block(ws, F, r, "METHODOLOGY AND CALCULATION NOTES", methodology_rows(an, meta, "sets"), 18)
        return
    S = an.sites
    G = len(S)
    hdr = 12
    first, last = hdr + 2, hdr + 1 + G
    total_r = hdr + 1 + G
    xt = total_r + 1
    tot = lambda f: sum(f(s) for s in S)
    due, mc = tot(lambda s: s.due_visits), tot(lambda s: s.main_compliant)
    texp, ttc = tot(lambda s: s.expected), tot(lambda s: s.timely_complete)
    _tiles(ws, F, 3, [("EXPECTED REQUIRED WINDOWS", 0, 3, "=E%d" % xt, texp, F.kpi_int), ("COMPLETE FIVE-PARAMETER WINDOWS", 4, 7, "=H%d" % xt, tot(lambda s: s.complete_windows), F.kpi_int),
                      ("TIMELY + COMPLETE WINDOWS", 8, 11, "=I%d" % xt, ttc, F.kpi_int), ("MAIN COMPLIANCE (DUE VISITS)", 12, 17, "=P%d" % xt, mc / due if due else "N/A", F.kpi_pct)])
    _tiles(ws, F, 6, [("INCOMPLETE WINDOWS", 0, 3, "=J%d" % xt, tot(lambda s: s.incomplete_windows), F.kpi_int), ("MISSING WINDOWS", 4, 7, "=K%d" % xt, tot(lambda s: s.missing_windows), F.kpi_int),
                      ("MACHINE-PREFERRED READINGS", 8, 11, "=L%d" % xt, tot(lambda s: s.machine_n), F.kpi_int), ("SOURCE DISAGREEMENTS", 12, 17, "=N%d" % xt, tot(lambda s: s.disagreements), F.kpi_int)])
    k30, kk = tot(lambda s: s.first_vital_within_30), tot(lambda s: s.first_vital_known)
    ws.write_string(9, 0, "Supplementary (diagnostic only, not a requirement): first post-admission vital within 30 minutes: %s of %s due or recorded visits. BloodSugar / RBS never contributes to completeness." % (format(k30, ","), format(kk, ",")), F.small)
    ws.write_string(10, 0, "A window is complete only when all five distinct parameters are available inside it by its deadline; later readings never repair an earlier window.", F.small)
    ws.set_row(11, 22)
    ws.merge_range(11, 0, 11, 17, "SITE + CATEGORY FIVE-PARAMETER SUMMARY", F.section)
    ws.set_row(hdr, 44)
    for i, h in enumerate(SET_SITE_HEADERS):
        ws.write_string(hdr, i, h, F.th)
    for i, h in enumerate(["Site | Category", "Timely + Complete", "Incomplete", "Missing", "Machine", "Primary Fallback"]):
        ws.write_string(hdr, 19 + i, h, F.th_teal)
    thr = an.config.site_threshold_pct / 100.0
    for k, s in enumerate(S):
        r = hdr + 1 + k
        x = r + 1
        pct = s.main_compliant / s.due_visits if s.due_visits else None
        ws.write_string(r, 0, s.site, F.txt)
        ws.write_string(r, 1, s.category, F.txt)
        ws.write_number(r, 2, s.interval_hours, F.txt_c)
        for col, val in ((3, s.due_visits), (4, s.expected), (5, s.actual), (6, s.windows_with_records), (7, s.complete_windows), (8, s.timely_complete),
                         (9, s.incomplete_windows), (10, s.missing_windows), (11, s.machine_n), (12, s.primary_n), (13, s.disagreements), (14, s.main_compliant)):
            ws.write_number(r, col, val, F.int)
        ws.write_formula(r, 15, '=IF(D%d=0,"N/A",O%d/D%d)' % (x, x, x), F.pct, pct if pct is not None else "N/A")
        ws.write_formula(r, 16, '=IF(D%d=0,"Not Due",IF(P%d>=%s,"Compliant","Non-Compliant"))' % (x, x, repr(thr)), F.txt_c,
                         "Not Due" if pct is None else ("Compliant" if pct >= thr else "Non-Compliant"))
        ws.write_string(r, 17, "Windows per admission; machine-first; due visits only in the denominator", F.txt)
        ws.write_formula(r, 19, '=A%d&" | "&B%d' % (x, x), F.txt, "%s | %s" % (s.site, s.category))
        ws.write_formula(r, 20, "=I%d" % x, F.int, s.timely_complete)
        ws.write_formula(r, 21, "=J%d" % x, F.int, s.incomplete_windows)
        ws.write_formula(r, 22, "=K%d" % x, F.int, s.missing_windows)
        ws.write_formula(r, 23, "=L%d" % x, F.int, s.machine_n)
        ws.write_formula(r, 24, "=M%d" % x, F.int, s.primary_n)
    r = total_r
    ws.write_string(r, 0, "TOTAL", F.total_txt)
    ws.write_string(r, 1, "All groups", F.total_txt)
    ws.write_string(r, 2, "", F.total_txt)
    totals = {3: due, 4: texp, 5: tot(lambda s: s.actual), 6: tot(lambda s: s.windows_with_records), 7: tot(lambda s: s.complete_windows), 8: ttc,
              9: tot(lambda s: s.incomplete_windows), 10: tot(lambda s: s.missing_windows), 11: tot(lambda s: s.machine_n),
              12: tot(lambda s: s.primary_n), 13: tot(lambda s: s.disagreements), 14: mc}
    for col, val in totals.items():
        L = _col(col)
        ws.write_formula(r, col, "=SUM(%s%d:%s%d)" % (L, first, L, last), F.total_int, val)
    ws.write_formula(r, 15, '=IF(D%d=0,"N/A",O%d/D%d)' % (xt, xt, xt), F.total_pct, mc / due if due else "N/A")
    ws.write_formula(r, 16, '=IF(D%d=0,"Not Due",IF(P%d>=%s,"Compliant","Non-Compliant"))' % (xt, xt, repr(thr)), F.total_txt,
                     "Not Due" if not due else ("Compliant" if mc / due >= thr else "Non-Compliant"))
    ws.write_string(r, 17, "Overall = visit-weighted", F.total_txt)
    ws.autofilter(hdr, 0, hdr + G, 17)
    _status_cf(ws, "Q%d:Q%d" % (first, xt), F)
    sheet = ws.get_name()
    cr = total_r + 3
    c1 = wb.add_chart({"type": "column", "subtype": "stacked"})
    for nm, ci, colr in (("Timely + complete windows", 20, "#70AD47"), ("Incomplete windows", 21, "#ED7D31"), ("Missing windows", 22, "#C00000")):
        c1.add_series({"name": nm, "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, ci, hdr + G, ci], "fill": {"color": colr}})
    c1.set_title({"name": "Required-window outcomes by Site + Category"})
    c1.set_x_axis({"num_font": {"rotation": -45}})
    c1.set_legend({"position": "bottom"})
    c1.set_size({"width": 760, "height": 340})
    ws.insert_chart(cr, 0, c1)
    c2 = wb.add_chart({"type": "column", "subtype": "stacked"})
    c2.add_series({"name": "Machine-preferred readings", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 23, hdr + G, 23], "fill": {"color": TEAL}})
    c2.add_series({"name": "Primary fallback readings", "categories": [sheet, hdr + 1, 19, hdr + G, 19], "values": [sheet, hdr + 1, 24, hdr + G, 24], "fill": {"color": "#A5A5A5"}})
    c2.set_title({"name": "Parameter source used (machine-first)"})
    c2.set_x_axis({"num_font": {"rotation": -45}})
    c2.set_legend({"position": "bottom"})
    c2.set_size({"width": 760, "height": 340})
    ws.insert_chart(cr, 9, c2, {"x_offset": 30})
    _notes_block(ws, F, cr + 19, "METHODOLOGY AND CALCULATION NOTES", methodology_rows(an, meta, "sets"), 18)


def _detail_setup(ws) -> None:
    ws.hide_gridlines(2)
    ws.set_zoom(90)
    widths = [14, 12, 12, 12, 10, 18, 13, 20, 20, 12, 10, 10, 10, 12, 13, 13, 12, 12, 12, 14, 12, 13, 16, 16, 20, 11, 14, 11, 11, 12, 46, 60, 11, 11, 12, 12]
    for i, w in enumerate(widths):
        ws.set_column(i, i, w)


def _detail_header(ws, F, row: int) -> None:
    ws.set_row(row, 56)
    for i, h in enumerate(DETAIL_HEADERS):
        ws.write_string(row, i, h, F.th)


def _failure_reason(v) -> str:
    if v.main_status == "Not Verifiable":
        return "Main compliance cannot be verified: mandatory parameter source column missing."
    if v.main_status == "Not Due":
        return ""
    return v.win.reason if v.win else ""


def write_detail_sheets(wb, sheets, F, an: Analysis, meta: ReportMeta) -> List[str]:
    cap = detail_capacity(meta.row_limit)
    n = len(an.visits)
    names = [s.get_name() for s in sheets]
    avail = an.set_status == "calculated"
    for si, ws in enumerate(sheets):
        _detail_setup(ws)
        if si == 0:
            ws.set_row(0, 28)
            ws.merge_range(0, 0, 0, 12, "%s %d  |  PATIENT VISIT DETAIL" % (meta.month_name.upper(), meta.year), F.title)
            ws.write_string(1, 0, "One row for every eligible MRNo + VisitNo (%s visits). Authorised patient-level identifiers: handle under your data-protection policy. Main = window-based five-parameter method; Historical = gap-based method." % format(n, ","), F.small)
            if len(sheets) > 1:
                ws.write_string(2, 0, "This table exceeds Excel's %s-row limit; no row was dropped. It continues on: %s" % (format(meta.row_limit, ","), ", ".join(names[1:])), F.banner_warn)
        else:
            ws.write_string(0, 0, "%s %d  |  PATIENT VISIT DETAIL (continued, part %d of %d)" % (meta.month_name.upper(), meta.year, si + 1, len(sheets)), F.section)
        _detail_header(ws, F, DETAIL_FIRST_ROW)
    cur, r, cnt = 0, DETAIL_FIRST_ROW + 1, 0
    check = meta.cancel_check
    for i, v in enumerate(an.visits):
        if cnt >= cap:
            cur += 1
            r = DETAIL_FIRST_ROW + 1
            cnt = 0
        if check and i % 5000 == 0 and check():
            raise _Cancelled()
        ws = sheets[cur]
        x = r + 1
        w = v.win
        ws.write_string(r, 0, v.mrno, F.txt)
        ws.write_string(r, 1, v.visitno, F.txt)
        ws.write_string(r, 2, v.adm_no or "", F.txt)
        ws.write_string(r, 3, v.er, F.txt)
        ws.write_string(r, 4, v.priority_raw, F.txt_c)
        ws.write_string(r, 5, v.ward, F.txt)
        ws.write_string(r, 6, v.category, F.txt)
        ws.write_number(r, 7, ms_to_serial(v.adm_ms), F.dt)
        ws.write_number(r, 8, ms_to_serial(v.dis_ms), F.dt)
        ws.write_number(r, 9, v.los_hours, F.dec)
        ws.write_number(r, 10, v.interval_hours, F.txt_c)
        ws.write_number(r, 11, v.expected, F.int)
        ws.write_number(r, 12, v.actual, F.int)
        notes = []
        if v.multi_ward:
            notes.append("Multiple wards: %s." % v.ward_all)
        if v.text_visitno:
            notes.append("Text VisitNo retained and flagged.")
        if avail and w is not None:
            ws.write_number(r, 13, w.windows_with_records, F.int)
            ws.write_number(r, 14, w.complete_windows, F.int)
            ws.write_number(r, 15, w.timely_complete, F.int)
            ws.write_number(r, 16, w.missing_windows, F.int)
            ws.write_number(r, 17, w.incomplete_windows, F.int)
            ws.write_formula(r, 18, '=O%d&" / "&L%d' % (x, x), F.txt_c, "%d / %d" % (w.complete_windows, w.expected))
            ws.write_formula(r, 19, '=P%d&" / "&L%d' % (x, x), F.txt_c, w.ratio_text)
            ws.write_formula(r, 20, '=IF(L%d=0,"N/A",P%d/L%d)' % (x, x, x), F.pct, "N/A" if w.expected == 0 else w.timely_complete / w.expected)
            ws.write_formula(r, 21, '=IF(L%d=0,"N/A",IF(P%d=L%d,1,0))' % (x, x, x), F.pct, "N/A" if w.expected == 0 else (1 if w.timely_complete == w.expected else 0))
            if w.first_post_ms is not None:
                ws.write_number(r, 24, ms_to_serial(w.first_post_ms), F.dt)
                ws.write_number(r, 25, w.first_delay_min, F.dec)
            else:
                ws.write_string(r, 24, "None recorded", F.txt_c)
                ws.write_string(r, 25, "N/A", F.txt_c)
            ws.write_string(r, 26, w.within_30, F.txt_c)
            ws.write_string(r, 27, "Yes" if w.machine else "No", F.txt_c)
            ws.write_string(r, 28, "Yes" if w.primary else "No", F.txt_c)
            ws.write_string(r, 29, "Yes" if w.disagreements else "No", F.txt_c)
            ws.write_number(r, 33, w.machine, F.int)
            ws.write_number(r, 34, w.primary, F.int)
            ws.write_number(r, 35, w.disagreements, F.int)
            notes += w.notes
        else:
            for col in (13, 14, 15, 16, 17, 18, 19, 20, 21, 24, 25, 26, 27, 28, 29, 33, 34, 35):
                ws.write_string(r, col, NOT_VERIFIABLE if v.expected else NOT_AVAILABLE, F.txt_c)
            if v.expected == 0:
                for col in (18, 19, 20, 21):
                    ws.write_string(r, col, "N/A", F.txt_c)
            notes.append("Mandatory parameter source column missing: main compliance cannot be verified; historical status in column X.")
        ws.write_string(r, 22, v.main_status, F.txt_c)
        ws.write_string(r, 23, v.status, F.txt_c)
        ws.write_string(r, 30, _failure_reason(v), F.txt)
        ws.write_string(r, 31, " ".join(notes), F.txt)
        ws.write_string(r, 32, "P%d" % v.priority, F.txt_c)
        r += 1
        cnt += 1
    for si, ws in enumerate(sheets):
        last = DETAIL_FIRST_ROW + (cap if si < len(sheets) - 1 else max(1, n - cap * (len(sheets) - 1)))
        ws.autofilter(DETAIL_FIRST_ROW, 0, last, len(DETAIL_HEADERS) - 1)
        _status_cf(ws, "W%d:X%d" % (DETAIL_FIRST_ROW + 2, last + 1), F)
    return names


def repeat_visit_rows(an: Analysis):
    """Patients with >= 2 Non-Compliant DUE visits (main status). Not Due / Not Verifiable visits never count as failures."""
    by = defaultdict(list)
    for v in an.visits:
        by[v.mrno].append(v)
    out = []
    for mrno, vs in by.items():
        due = [v for v in vs if v.main_status in ("Compliant", "Non-Compliant")]
        nc = [v for v in due if v.main_status == "Non-Compliant"]
        if len(nc) >= 2:
            out.append((mrno, len(vs), len(due), nc))
    out.sort(key=lambda t: (-len(t[3]), t[0]))
    return out


def write_review_sheet(wb, ws, F, an: Analysis, meta: ReportMeta) -> int:
    ws.hide_gridlines(2)
    for i, w in enumerate([14, 12, 10, 14, 14, 14, 12, 12, 11, 13, 14, 80]):
        ws.set_column(i, i, w)
    ws.set_row(0, 28)
    ws.merge_range(0, 0, 0, 11, "%s %d  |  REPEAT NON-COMPLIANT VISITS (supporting review sheet)" % (meta.month_name.upper(), meta.year), F.title)
    groups = repeat_visit_rows(an)
    ws.write_string(1, 0, "Patients (MRNo) with two or more Non-Compliant DUE visits under the main method; one row per such visit. Not Due visits are never counted as failures. Contains patient identifiers.", F.small)
    ws.write_string(2, 0, "Patients flagged: %d" % len(groups), F.small)
    for i, h in enumerate(REVIEW_HEADERS):
        ws.write_string(DETAIL_FIRST_ROW - 1, i, h, F.th)
    r = DETAIL_FIRST_ROW
    cap = meta.row_limit - r - 1
    total = sum(len(g[3]) for g in groups)
    if total > cap:
        raise ValueError("The repeat-visit review exceeds the Excel row limit; it cannot be written without truncation.")
    if not groups:
        ws.write_string(r, 0, "No patient has two or more Non-Compliant due visits in this month." if an.set_status == "calculated" else "Main compliance is Not Verifiable for this source.", F.txt)
        r += 1
    for mrno, n_all, n_due, nc in groups:
        for v in sorted(nc, key=lambda x: x.visitno):
            x = r + 1
            ws.write_string(r, 0, mrno, F.txt)
            ws.write_number(r, 1, n_all, F.int)
            ws.write_number(r, 2, n_due, F.int)
            ws.write_number(r, 3, len(nc), F.int)
            ws.write_formula(r, 4, "=C%d-D%d" % (x, x), F.int, n_due - len(nc))
            ws.write_formula(r, 5, '=IF(C%d=0,"N/A",D%d/C%d)' % (x, x, x), F.pct, len(nc) / n_due)
            ws.write_string(r, 6, v.visitno, F.txt)
            ws.write_string(r, 7, v.er, F.txt)
            ws.write_number(r, 8, v.expected, F.int)
            ws.write_number(r, 9, v.win.timely_complete, F.int)
            ws.write_string(r, 10, v.main_status, F.txt_c)
            ws.write_string(r, 11, _failure_reason(v), F.txt)
            r += 1
    ws.autofilter(DETAIL_FIRST_ROW - 1, 0, max(DETAIL_FIRST_ROW, r - 1), len(REVIEW_HEADERS) - 1)
    _status_cf(ws, "K%d:K%d" % (DETAIL_FIRST_ROW + 1, max(DETAIL_FIRST_ROW + 1, r)), F)
    return total


def write_management_workbook(path: str, an: Analysis, meta: ReportMeta, tmpdir: Optional[str] = None) -> List[str]:
    """Create the standalone management workbook. Returns every worksheet written, in tab order."""
    mon_name, set_name, det_name = sheet_names(an.month)
    rev_name = review_sheet_name(an.month)
    meta.monitoring_sheet_name, meta.set_sheet_name, meta.detail_sheet_name, meta.review_sheet_name = mon_name, set_name, det_name, rev_name
    n_det = detail_sheet_count(len(an.visits), meta.row_limit)
    opts = {"constant_memory": True, "strings_to_numbers": False, "strings_to_formulas": False, "strings_to_urls": False}
    if tmpdir:
        opts["tmpdir"] = tmpdir
    wb = xlsxwriter.Workbook(path, opts)
    wb.set_properties({"title": "ChildLife Vital Compliance %s %d" % (meta.month_name, meta.year), "author": "ChildLife Vital Compliance Reporter",
                       "comments": "Engine %s / config %s / %s %s" % (ENGINE_VERSION, CONFIG_VERSION, METHOD_NAME, METHOD_VERSION)})
    F = _Fmt(wb)
    ws1 = wb.add_worksheet(mon_name)
    ws2 = wb.add_worksheet(set_name)
    det = [wb.add_worksheet(det_name)] + [wb.add_worksheet(continuation_name(an.month, i + 2)) for i in range(n_det - 1)]
    ws4 = wb.add_worksheet(rev_name)
    meta.generated_sheets[:] = [mon_name, set_name] + [d.get_name() for d in det] + [rev_name]
    if n_det > 1:
        msg = ("The patient detail table exceeds Excel's %s-row worksheet limit; no row was dropped. The remaining rows continue on %s (same columns)."
               % (format(meta.row_limit, ","), ", ".join(d.get_name() for d in det[1:])))
        meta.warnings.append(msg)
        meta.overflow_notes.append(msg)
    try:
        write_main_sheet(wb, ws1, F, an, meta)
        write_set_sheet(wb, ws2, F, an, meta)
        write_detail_sheets(wb, det, F, an, meta)
        write_review_sheet(wb, ws4, F, an, meta)
    finally:
        wb.close()
    return list(meta.generated_sheets)
