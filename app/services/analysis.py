"""Visit construction, scoring and aggregation over the staged raw rows.

One streaming pass over ``raw`` (ordered by visit) builds one record per eligible visit. Nothing is repaired
silently: every exclusion and every anomaly is counted and surfaced in the validation summary.
"""
from __future__ import annotations

import itertools
import sqlite3
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

from app.calculations.classify import visit_category
from app.calculations.monitoring import compute_monitoring
from app.calculations.windows import NOT_DUE, NOT_VERIFIABLE, VisitWindowResult, VitalRow, evaluate_windows
from app.calculations.timeutil import month_bounds_ms, ms_to_serial, serial_to_ms
from app.config import DEFAULT_CONFIG, MACHINE_COLUMNS, READING_COLUMNS, ReportConfig
from app.utils.ids import clean_text, is_null_placeholder, parse_priority, priority_token

Progress = Optional[Callable[[str, Optional[float]], None]]


class Cancelled(Exception):
    pass


@dataclass
class VisitRecord:
    mrno: str
    visitno: str
    adm_no: str
    er: str
    priority: int
    site: str
    ward: str
    category: str
    adm_ms: int
    dis_ms: int
    los_hours: float
    interval_hours: int
    expected: int
    actual: int
    timely: int
    missing_late: int
    compliant: bool
    zero_expected: bool
    multi_ward: bool
    late_intervals: int
    ward_all: str = ""                 # every distinct source Ward_Category value of the visit, exactly as in the source
    text_visitno: bool = False         # VisitNo is non-numeric source text (e.g. 'CMC'), retained and flagged
    win: Optional[VisitWindowResult] = None      # window-based five-parameter result (None = parameters not verifiable)
    priority_raw: str = ""             # the Priority exactly as it appeared in the source (traceability)

    @property
    def status(self) -> str:
        """HISTORICAL monitoring status (unchanged gap-based engine)."""
        return "Compliant" if self.compliant else "Non-Compliant"

    @property
    def main_status(self) -> str:
        """MAIN status: window-based timely + complete five-parameter compliance."""
        if self.expected == 0:
            return NOT_DUE
        return self.win.status if self.win is not None else NOT_VERIFIABLE


@dataclass
class SiteRow:
    site: str
    category: str
    interval_hours: int
    visits: int = 0
    compliant: int = 0
    los_sum: float = 0.0
    expected: int = 0
    actual: int = 0
    timely: int = 0
    zero_expected_visits: int = 0
    due_visits: int = 0
    due_compliant: int = 0
    # MAIN metric (window-based, five distinct parameters). Denominator = due visits (expected >= 1) only.
    main_due: int = 0
    main_not_due: int = 0
    main_compliant: int = 0
    main_noncompliant: int = 0
    main_not_verifiable: int = 0
    windows_with_records: int = 0
    complete_windows: int = 0
    timely_complete: int = 0
    incomplete_windows: int = 0
    missing_windows: int = 0
    machine_n: int = 0
    primary_n: int = 0
    disagreements: int = 0
    first_vital_within_30: int = 0
    first_vital_known: int = 0

    @property
    def main_pct(self) -> Optional[float]:
        return None if self.main_due == 0 else 100.0 * self.main_compliant / self.main_due

    def main_status_text(self, threshold: float) -> str:
        if self.main_not_verifiable:
            return "Not Verifiable"
        p = self.main_pct
        if p is None:
            return "Not Due"
        return "Compliant" if p >= threshold else "Non-Compliant"

    @property
    def non_compliant(self) -> int:
        return self.visits - self.compliant

    @property
    def avg_los(self) -> float:
        return self.los_sum / self.visits if self.visits else 0.0

    @property
    def pct(self) -> float:
        return 100.0 * self.compliant / self.visits if self.visits else 0.0

    def status(self, threshold: float) -> str:
        return "Compliant" if self.pct >= threshold else "Non-Compliant"


@dataclass
class Analysis:
    year: int
    month: int
    period_start_ms: int
    period_end_ms: int
    cutoff_ms: Optional[int]
    config: ReportConfig
    visits: List[VisitRecord] = field(default_factory=list)
    sites: List[SiteRow] = field(default_factory=list)
    counts: Counter = field(default_factory=Counter)
    set_status: str = "unavailable"                 # unavailable | calculated | failed
    set_message: str = ""
    set_issue_counts: Counter = field(default_factory=Counter)
    unknown_priority_tokens: Counter = field(default_factory=Counter)
    reconciliation: List[Tuple[str, bool, str]] = field(default_factory=list)
    timings: Dict[str, float] = field(default_factory=dict)
    date_system: str = "1900"

    @property
    def total_visits(self) -> int:
        return len(self.visits)

    @property
    def total_compliant(self) -> int:
        return sum(1 for v in self.visits if v.compliant)

    @property
    def reconciled(self) -> bool:
        return all(ok for _n, ok, _m in self.reconciliation)


def _distinct(vals):
    out = []
    for v in vals:
        if v is not None and v not in out:
            out.append(v)
    return out


def build_visits(db: sqlite3.Connection, year: int, month: int, cfg: ReportConfig = DEFAULT_CONFIG,
                 date_system: str = "1900", sets_available: bool = False, site_alt_present: bool = False,
                 cutoff_ms: Optional[int] = None, progress: Progress = None,
                 should_cancel: Optional[Callable[[], bool]] = None) -> Analysis:
    start_ms, end_ms = month_bounds_ms(year, month)
    if cfg.text_visitno_policy == "exclude":
        db.execute("UPDATE raw SET idflag=2 WHERE idflag=4")      # optional documented alternative; default is "retain"
    an = Analysis(year, month, start_ms, end_ms, cutoff_ms, cfg, date_system=date_system)
    c = an.counts
    res = cfg.timestamp_resolution_ms
    ds = date_system
    total_rows = db.execute("SELECT COUNT(*) FROM raw WHERE dup=0 AND idflag IN (0,4)").fetchone()[0]
    c["rows_scanned_total"] = db.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
    c["rows_duplicate_sheet_records"] = db.execute("SELECT COUNT(*) FROM raw WHERE dup=1").fetchone()[0]
    c["rows_embedded_header"] = db.execute("SELECT COUNT(*) FROM raw WHERE idflag=3").fetchone()[0]
    c["rows_invalid_mrno"] = db.execute("SELECT COUNT(*) FROM raw WHERE idflag=1").fetchone()[0]
    c["rows_invalid_visitno"] = db.execute("SELECT COUNT(*) FROM raw WHERE idflag=2").fetchone()[0]
    c["visits_invalid_visitno"] = db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM raw WHERE idflag=2 AND dup=0 GROUP BY kmr, VisitNo)").fetchone()[0]
    c["rows_text_visitno"] = db.execute("SELECT COUNT(*) FROM raw WHERE idflag=4 AND dup=0").fetchone()[0]
    c["visits_text_visitno_scanned"] = db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM raw WHERE idflag=4 AND dup=0 GROUP BY kmr, kvn)").fetchone()[0]

    # r[12] SiteAlt | r[13..17] primary HRate,RRate,Temp,Saturation,BloodPressure | r[18..22] machine (_M) | r[23] VitalOrder
    sel = ("SELECT r.sheet_idx, r.rownum, r.kmr, r.kvn, r.adm_no, r.ER, r.Priority, r.Ward_Category, "
           "r.AdmissionTime, r.VitalTime, r.DISCHARGE_DATE, r.idflag, "
           "x.SiteAlt, x.HRate, x.RRate, x.Temp, x.Saturation, x.BloodPressure, "
           "x.HRate_M, x.RRate_M, x.Temp_M, x.Saturation_M, x.BloodPressure_M, r.VitalOrder "
           "FROM raw r LEFT JOIN raw_extra x ON x.sheet_idx=r.sheet_idx AND x.rownum=r.rownum")
    sel += " WHERE r.dup=0 AND r.idflag IN (0,4) ORDER BY r.kmr, r.kvn, r.VitalTime, r.sheet_idx, r.rownum"
    cur = db.execute(sel)

    sites: Dict[Tuple[str, str], SiteRow] = {}
    seen_rows = 0
    set_events_total = 0
    t0 = time.time()
    for (kmr, kvn), grp in itertools.groupby(cur, key=lambda r: (r[2], r[3])):
        rows = list(grp)
        seen_rows += len(rows)
        if should_cancel and c["visits_scanned"] % 2000 == 0 and should_cancel():
            raise Cancelled()
        c["visits_scanned"] += 1
        if progress and c["visits_scanned"] % 5000 == 0 and total_rows:
            progress("Calculating visits", min(1.0, seen_rows / total_rows))

        # ---- Priority 3 (row level, October policy) -------------------------------------------------
        kept, p3_rows = [], 0
        unknown_pri = 0
        for r in rows:
            p = parse_priority(r[6])
            if p == cfg.excluded_priority:
                p3_rows += 1
            elif p in (1, 2):
                kept.append((r, p))
            else:
                unknown_pri += 1
                an.unknown_priority_tokens[priority_token(r[6])] += 1
        c["rows_priority3_excluded"] += p3_rows
        if not kept:
            if p3_rows:
                c["visits_priority3_excluded"] += 1
            else:
                c["visits_excluded_unknown_priority"] += 1
            continue
        if p3_rows:
            c["visits_with_mixed_priority3_rows"] += 1
        if unknown_pri:
            c["visits_excluded_unknown_priority"] += 1
            continue
        pris = _distinct(p for _r, p in kept)
        krows = [r for r, _p in kept]

        # ---- ward ---------------------------------------------------------------------------------
        category, ward, n_wards, bad_ward, ward_all = visit_category((r[7] for r in krows), cfg.non_critical_keyword)
        if category is None:
            c["visits_excluded_invalid_ward"] += 1
            c["rows_invalid_ward"] += sum(1 for r in krows if visit_category([r[7]])[0] is None)
            continue

        # ---- site / metadata conflicts -----------------------------------------------------------------
        if site_alt_present and any((clean_text(r[5]) or "").casefold() != (clean_text(r[12]) or "").casefold() for r in krows):
            c["visits_excluded_site_column_conflict"] += 1      # ER and loc_code disagree: blocked, never silently resolved
            continue
        ers = _distinct(clean_text(r[5]) for r in krows)
        if not ers:
            c["visits_excluded_invalid_site"] += 1
            continue
        if len(ers) > 1 or len(pris) > 1:
            c["visits_excluded_conflicting_metadata"] += 1
            continue
        adm_nos = _distinct(clean_text(r[4]) if not isinstance(r[4], (int, float)) else str(int(r[4])) for r in krows)
        if len(adm_nos) > 1:
            c["visits_excluded_conflicting_metadata"] += 1
            continue

        # ---- timestamps (documented exception policy) -------------------------------------------------
        # A visit is scored only when its visit-level timestamps are unambiguous. If SOME kept rows carry a valid value
        # and others a missing/invalid one, or several different valid values exist, the visit is NOT scored using only
        # its convenient rows: it is excluded, counted under a dedicated reason and reported.
        adm_vals = [serial_to_ms(r[8], res, ds) for r in krows]
        adm_valid = _distinct(a for a in adm_vals if a is not None)
        c["rows_invalid_admission"] += sum(1 for a in adm_vals if a is None)
        if not adm_valid:
            c["visits_excluded_invalid_admission"] += 1
            continue
        if any(a is None for a in adm_vals):
            c["visits_excluded_partial_timestamps"] += 1
            continue
        if len(adm_valid) > 1:
            c["visits_excluded_conflicting_metadata"] += 1
            continue
        adm_ms = adm_valid[0]
        if adm_ms < start_ms or adm_ms > end_ms or (cutoff_ms is not None and adm_ms > cutoff_ms):
            c["visits_outside_reporting_period"] += 1
            continue
        dis_raw = [r[10] for r in krows]
        dis_vals = [serial_to_ms(d, res, ds) for d in dis_raw]
        dis_valid = _distinct(d for d in dis_vals if d is not None)
        if not dis_valid:
            if all(is_null_placeholder(d) for d in dis_raw):
                c["visits_excluded_missing_discharge"] += 1
            else:
                c["visits_excluded_invalid_discharge"] += 1
            continue
        if any(d is None for d in dis_vals):
            c["visits_excluded_partial_timestamps"] += 1
            continue
        if len(dis_valid) > 1:
            c["visits_excluded_conflicting_metadata"] += 1
            continue
        dis_ms = dis_valid[0]
        if dis_ms < adm_ms:
            c["visits_excluded_negative_los"] += 1
            continue

        vital_ms: List[int] = []
        bad_vital = 0
        for r in krows:
            v = serial_to_ms(r[9], res, ds)
            if v is not None:
                vital_ms.append(v)
            elif is_null_placeholder(r[9]):
                c["rows_missing_vitaltime"] += 1
            else:
                c["rows_invalid_vitaltime"] += 1
                bad_vital += 1
        if bad_vital:
            c["visits_excluded_invalid_vitaltime"] += 1          # an unreadable vital timestamp makes the visit ambiguous
            continue

        interval_min = cfg.critical_interval_minutes if category == "Critical" else cfg.non_critical_interval_minutes
        m = compute_monitoring(adm_ms, dis_ms, vital_ms, interval_min)
        site = ers[0]
        adm_no = adm_nos[0] if adm_nos else ""
        v = VisitRecord(kmr, kvn, adm_no or "", site, pris[0], site, ward, category, adm_ms, dis_ms,
                        m.los_ms / 3_600_000.0, interval_min // 60, m.expected, m.actual, m.timely,
                        m.missing_late, m.compliant, m.expected == 0, n_wards > 1, m.late_intervals,
                        ward_all=ward_all, text_visitno=any(r[11] == 4 for r in krows),
                        priority_raw=str(krows[0][6]).strip() if not isinstance(krows[0][6], float) else
                        ("%d" % krows[0][6] if krows[0][6] == int(krows[0][6]) else str(krows[0][6])))
        c["rows_vital_timestamps_actual"] += m.actual
        c["vitals_at_admission"] += m.at_admission
        c["vitals_before_admission"] += m.before_admission
        c["vitals_after_discharge"] += m.after_discharge
        c["vitals_duplicate_in_stay"] += m.duplicate_in_stay
        if n_wards > 1:
            c["visits_multiple_wards"] += 1
        if v.text_visitno:
            c["visits_text_visitno_eligible"] += 1
            c["visits_text_visitno_compliant"] += v.compliant

        if sets_available:
            vrows = []
            for r in krows:
                t = serial_to_ms(r[9], res, ds)
                if t is None:
                    continue
                vals = dict(zip(READING_COLUMNS, r[13:18]))
                vals.update(dict(zip(MACHINE_COLUMNS, r[18:23])))
                vo = r[23]
                vo = int(vo) if isinstance(vo, (int, float)) and not isinstance(vo, bool) and vo == int(vo) else None
                vrows.append(VitalRow(t, vals, vo))
            w = evaluate_windows(adm_ms, dis_ms, interval_min, vrows, verifiable=True)
            if w.expected != m.expected:                                       # invariant: same FLOOR rule as the historical engine
                c["window_expected_mismatch"] += 1
            v.win = w
            c["window_admission_records"] += w.admission_records
            c["window_fragment_records"] += w.fragment_records
            c["window_outside_records"] += w.outside_records
            c["window_rows_without_required_parameter"] += w.rows_without_required
            c["visits_vitalorder_sequence_gap"] += w.sequence_gap

        an.visits.append(v)
        key = (site, category)
        s = sites.get(key)
        if s is None:
            s = sites[key] = SiteRow(site, category, interval_min // 60)
        s.visits += 1
        s.compliant += v.compliant
        s.los_sum += v.los_hours
        s.expected += v.expected
        s.actual += v.actual
        s.timely += v.timely
        if v.zero_expected:
            s.zero_expected_visits += 1
        else:
            s.due_visits += 1
            s.due_compliant += v.compliant
        ms_ = v.main_status
        if ms_ == NOT_DUE:
            s.main_not_due += 1
        elif ms_ == NOT_VERIFIABLE:
            s.main_not_verifiable += 1
        else:
            s.main_due += 1
            if ms_ == "Compliant":
                s.main_compliant += 1
            else:
                s.main_noncompliant += 1
        if v.win is not None:
            w = v.win
            s.windows_with_records += w.windows_with_records
            s.complete_windows += w.complete_windows
            s.timely_complete += w.timely_complete
            s.incomplete_windows += w.incomplete_windows
            s.missing_windows += w.missing_windows
            s.machine_n += w.machine
            s.primary_n += w.primary
            s.disagreements += w.disagreements
            if w.first_delay_min is not None or w.within_30 == "No post-admission vital":
                s.first_vital_known += 1
                s.first_vital_within_30 += w.within_30 == "Yes"

    an.sites = [sites[k] for k in sorted(sites)]
    c["visits_eligible"] = len(an.visits)
    c["visits_compliant"] = an.total_compliant
    c["visits_non_compliant"] = len(an.visits) - an.total_compliant
    c["visits_eligible_critical"] = sum(1 for v in an.visits if v.category == "Critical")
    c["visits_eligible_non_critical"] = len(an.visits) - c["visits_eligible_critical"]
    c["visits_zero_expected"] = sum(1 for v in an.visits if v.zero_expected)
    c["visits_with_expected"] = len(an.visits) - c["visits_zero_expected"]
    c["sites"] = len({s.site for s in an.sites})
    c["site_category_groups"] = len(an.sites)
    an.timings["visit_pass_seconds"] = round(time.time() - t0, 1)
    c["main_due_visits"] = sum(1 for v in an.visits if v.main_status in ("Compliant", "Non-Compliant"))
    c["main_not_due_visits"] = sum(1 for v in an.visits if v.main_status == NOT_DUE)
    c["main_not_verifiable_visits"] = sum(1 for v in an.visits if v.main_status == NOT_VERIFIABLE)
    c["main_compliant_visits"] = sum(1 for v in an.visits if v.main_status == "Compliant")
    c["main_non_compliant_visits"] = sum(1 for v in an.visits if v.main_status == "Non-Compliant")
    if sets_available:
        an.set_status = "calculated"
    run_reconciliation(an)
    return an


def run_reconciliation(an: Analysis) -> None:
    """Mandatory cross-checks. Any failure blocks an unconditional success message."""
    chk: List[Tuple[str, bool, str]] = []
    n, comp = len(an.visits), sum(1 for v in an.visits if v.compliant)
    chk.append(("At least one eligible visit exists (an empty result is never a reconciliation success)", n > 0, "%d eligible" % n))
    non = n - comp
    chk.append(("Eligible visits = Compliant + Non-Compliant", n == comp + non == sum(1 for v in an.visits if v.status) , "%d = %d + %d" % (n, comp, non)))
    chk.append(("Sum of Site+Category unique visits = eligible visits", sum(s.visits for s in an.sites) == n,
                "%d vs %d" % (sum(s.visits for s in an.sites), n)))
    for label, vf, sf in (("Expected vitals", lambda v: v.expected, lambda s: s.expected),
                          ("Actual vitals", lambda v: v.actual, lambda s: s.actual),
                          ("Timely vitals", lambda v: v.timely, lambda s: s.timely)):
        a, b = sum(vf(v) for v in an.visits), sum(sf(s) for s in an.sites)
        chk.append(("Visit-level %s = Site-level %s" % (label, label), a == b, "%d vs %d" % (a, b)))
    a, b = comp, sum(s.compliant for s in an.sites)
    chk.append(("Compliant visits: visit-level = site-level", a == b, "%d vs %d" % (a, b)))
    keys = {(v.mrno, v.visitno) for v in an.visits}
    chk.append(("Each eligible visit appears exactly once", len(keys) == n, "%d unique of %d" % (len(keys), n)))
    chk.append(("No visit counted in both categories",
                len({(v.mrno, v.visitno) for v in an.visits if v.category == "Critical"} &
                    {(v.mrno, v.visitno) for v in an.visits if v.category == "Non-Critical"}) == 0, "disjoint"))
    chk.append(("Timely vitals never exceed in-stay actual vitals", all(v.timely <= v.actual for v in an.visits), ""))
    chk.append(("No negative LOS / counts", all(v.los_hours >= 0 and v.missing_late >= 0 and v.missing_late <= v.expected for v in an.visits), ""))
    if an.set_status == "calculated":
        W = [v.win for v in an.visits]
        due_n = sum(1 for v in an.visits if v.expected > 0)
        mc, mn = sum(x.main_compliant for x in an.sites), sum(x.main_noncompliant for x in an.sites)
        chk.append(("Main: Due visits = Main Compliant + Main Non-Compliant", due_n == mc + mn == sum(x.main_due for x in an.sites), "%d = %d + %d" % (due_n, mc, mn)))
        chk.append(("Main: Due + Not Due = eligible visits", due_n + sum(x.main_not_due for x in an.sites) == n, "%d + %d vs %d" % (due_n, sum(x.main_not_due for x in an.sites), n)))
        for label, vf, sf in (("expected checks", lambda w: w.expected, lambda s: s.expected),
                              ("windows with records", lambda w: w.windows_with_records, lambda s: s.windows_with_records),
                              ("complete five-parameter windows", lambda w: w.complete_windows, lambda s: s.complete_windows),
                              ("timely + complete windows", lambda w: w.timely_complete, lambda s: s.timely_complete),
                              ("incomplete windows", lambda w: w.incomplete_windows, lambda s: s.incomplete_windows),
                              ("missing windows", lambda w: w.missing_windows, lambda s: s.missing_windows),
                              ("machine-selected parameter readings", lambda w: w.machine, lambda s: s.machine_n),
                              ("primary-fallback parameter readings", lambda w: w.primary, lambda s: s.primary_n),
                              ("primary/machine disagreements", lambda w: w.disagreements, lambda s: s.disagreements)):
            a_, b_ = sum(vf(w) for w in W), sum(sf(s) for s in an.sites)
            chk.append(("Main: visit-level %s = site-level" % label, a_ == b_, "%d vs %d" % (a_, b_)))
        bad = sum(1 for w in W if w.expected != len(w.windows) or w.timely_complete > w.expected or w.complete_windows + w.incomplete_windows + w.missing_windows != w.expected)
        chk.append(("Main: every expected window is accounted for exactly once (complete + incomplete + missing = expected)", bad == 0, "%d violations" % bad))
        chk.append(("Main: window expected checks equal the historical FLOOR(LOS / interval)", an.counts["window_expected_mismatch"] == 0, "%d mismatches" % an.counts["window_expected_mismatch"]))
        chk.append(("Main: Compliant if and only if timely + complete windows = expected", all((v.main_status == "Compliant") == (v.win.timely_complete == v.expected) for v in an.visits if v.expected > 0), ""))
    an.reconciliation = chk
