"""Window-Based Timely + Complete Five-Parameter compliance (methodology W1.0, engine 2.1).

Historical monitoring (``monitoring.py``) is NOT touched and remains available as "Historical Monitoring v1".

Definitions (all timestamps are exact integer milliseconds)
  A = AdmissionTime, D = DischargeTime, I = interval (Critical 120 min, Non-Critical 240 min)
  E = FLOOR((D - A) / I)                       identical to the historical expected-check count
  Required window k (k = 1..E) = (A + (k-1)*I, A + k*I]     half-open: a reading exactly on a deadline belongs to the window
                                                              that ends there, never to both.
  A reading at/before A is an Initial/Admission Assessment (never a scheduled check); a reading after D is outside the stay;
  a reading beyond window E (the final partial fragment, which creates no due check under FLOOR) is counted separately and
  is never assigned to any window.

Five mandatory parameters: HRate, RRate, Temp, Saturation, BloodPressure. BloodSugar/RBS is NOT one of them and is not read.
Per parameter and source row: a valid MACHINE (_M) reading is selected first, otherwise a valid PRIMARY value, otherwise the
parameter is Missing. If both are valid and differ, the machine value is selected and a disagreement is counted. Values are never
averaged, never overwritten and a parameter is counted once.

Window completeness: the UNION of distinct valid parameters over all rows whose timestamp lies in the window. Rows are
combined only by (visit, window): same-timestamp rows are NOT collapsed or treated as conflicts - complementary rows add up and
repeated values never exceed one. Set Completion Time = timestamp of the row at which the fifth distinct parameter became
available. Readings of other windows never repair a window ("no borrowing"): consequently every complete window is completed by
its deadline, i.e. Complete five-parameter windows == Timely + Complete windows by construction (documented limitation; the
two columns are kept so a future approved grace/assembly policy can separate them).

Main metrics: T = windows that are complete; Fulfilment = T / E; Patient status: E == 0 -> "Not Due";
T == E -> "Compliant"; else "Non-Compliant"; parameter columns unavailable -> "Not Verifiable".
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.calculations.sets import parse_blood_pressure, parse_reading
from app.config import READING_COLUMNS

METHOD_NAME = "Window-Based Timely + Complete Five-Parameter Compliance"
METHOD_VERSION = "W1.0"
SRC_MACHINE, SRC_PRIMARY, SRC_MISSING = "Machine", "Primary fallback", "Missing"
MS_MIN = 60_000
FIRST_VITAL_TARGET_MIN = 30          # supplementary indicator only - NOT a requirement and NOT a grace period

COMPLIANT, NON_COMPLIANT, NOT_DUE, NOT_VERIFIABLE = "Compliant", "Non-Compliant", "Not Due", "Not Verifiable"


def valid_value(param: str, v: Any):
    """Parsed value if valid (float, or (sys, dia) for BloodPressure), else None."""
    return parse_blood_pressure(v) if param == "BloodPressure" else parse_reading(v)


@dataclass(frozen=True)
class Selection:
    source: str                      # Machine | Primary fallback | Missing
    value: Any = None
    disagree: bool = False


def select_parameter(param: str, primary: Any, machine: Any) -> Selection:
    m, p = valid_value(param, machine), valid_value(param, primary)
    if m is not None:
        return Selection(SRC_MACHINE, m, p is not None and p != m)
    if p is not None:
        return Selection(SRC_PRIMARY, p, False)
    return Selection(SRC_MISSING)


@dataclass
class VitalRow:
    t_ms: int
    values: Dict[str, Any]           # keys: HRate, HRate_M, RRate, RRate_M, ... (raw source values)
    vital_order: Optional[int] = None


@dataclass
class WindowResult:
    k: int
    start_ms: int
    end_ms: int
    records: int = 0
    present: Tuple[str, ...] = ()
    completion_ms: Optional[int] = None
    missing: Tuple[str, ...] = ()
    missing_later_in_stay: Tuple[str, ...] = ()
    machine: int = 0
    primary: int = 0
    disagreements: int = 0

    @property
    def complete(self) -> bool:
        return self.completion_ms is not None

    @property
    def timely_complete(self) -> bool:
        return self.completion_ms is not None and self.completion_ms <= self.end_ms


@dataclass
class VisitWindowResult:
    expected: int
    windows: List[WindowResult]
    actual_records: int
    admission_records: int
    outside_records: int             # before admission or after discharge
    fragment_records: int            # after the last required deadline but within the stay
    rows_without_required: int       # rows with a timestamp but no valid mandatory parameter (e.g. glucose-only)
    first_post_ms: Optional[int]
    first_delay_min: Optional[float]
    within_30: str                   # Yes | No | No post-admission vital
    machine: int
    primary: int
    disagreements: int
    sequence_gap: bool               # first VitalOrder > 1
    status: str
    notes: List[str] = field(default_factory=list)
    reason: str = ""

    @property
    def windows_with_records(self) -> int:
        return sum(1 for w in self.windows if w.records)

    @property
    def complete_windows(self) -> int:
        return sum(1 for w in self.windows if w.complete)

    @property
    def timely_complete(self) -> int:
        return sum(1 for w in self.windows if w.timely_complete)

    @property
    def missing_windows(self) -> int:
        return sum(1 for w in self.windows if not w.records)

    @property
    def incomplete_windows(self) -> int:
        return sum(1 for w in self.windows if w.records and not w.complete)

    @property
    def fulfilment(self) -> Optional[float]:
        return None if self.expected == 0 else self.timely_complete / self.expected

    @property
    def ratio_text(self) -> str:
        return "%d / %d" % (self.timely_complete, self.expected)

    @property
    def due(self) -> bool:
        return self.expected > 0


def _reason(res: "VisitWindowResult") -> str:
    if res.status != NON_COMPLIANT:
        return ""
    parts = []
    if res.missing_windows:
        parts.append("%d required window(s) missing" % res.missing_windows)
    if res.incomplete_windows:
        parts.append("%d window(s) contain incomplete five-parameter sets" % res.incomplete_windows)
    w1 = res.windows[0]
    if not w1.complete:
        parts.append("first required window incomplete")
    miss = sorted({m for w in res.windows if not w.complete for m in w.missing})
    if miss and len(miss) < 5:
        parts.append("missing " + ", ".join(miss))
    if any(w.records and not w.complete and w.missing_later_in_stay and set(w.missing) <= set(w.missing_later_in_stay) for w in res.windows):
        parts.append("required window completed after deadline (not credited)")
    return "; ".join(parts)


def evaluate_windows(adm_ms: int, dis_ms: int, interval_min: int, rows: Sequence[VitalRow], verifiable: bool = True) -> VisitWindowResult:
    I = interval_min * MS_MIN
    E = (dis_ms - adm_ms) // I
    wins = [WindowResult(k, adm_ms + (k - 1) * I, adm_ms + k * I) for k in range(1, E + 1)]
    sets: List[set] = [set() for _ in wins]
    admission = outside = fragment = no_req = 0
    machine = primary = dis = 0
    first_post: Optional[int] = None
    in_stay_params: List[Tuple[int, frozenset]] = []
    ordered = sorted(rows, key=lambda r: r.t_ms)
    for r in ordered:
        sel = {p: select_parameter(p, r.values.get(p), r.values.get(p + "_M")) for p in READING_COLUMNS}
        got = frozenset(p for p, s in sel.items() if s.source != SRC_MISSING)
        row_m = sum(1 for s in sel.values() if s.source == SRC_MACHINE)
        row_p = sum(1 for s in sel.values() if s.source == SRC_PRIMARY)
        row_d = sum(1 for s in sel.values() if s.disagree)
        machine += row_m
        primary += row_p
        dis += row_d
        if not got:
            no_req += 1
            continue
        t = r.t_ms
        if t <= adm_ms:
            if t == adm_ms:
                admission += 1
            else:
                outside += 1
            continue
        if t > dis_ms:
            outside += 1
            continue
        if first_post is None:
            first_post = t
        in_stay_params.append((t, got))
        k = -(-(t - adm_ms) // I)
        if k > E:
            fragment += 1
            continue
        w = wins[k - 1]
        w.records += 1
        w.machine += row_m
        w.primary += row_p
        w.disagreements += row_d
        s = sets[k - 1]
        before = len(s)
        s |= got
        if w.completion_ms is None and len(s) == len(READING_COLUMNS):
            w.completion_ms = t
    for w, s in zip(wins, sets):
        w.present = tuple(p for p in READING_COLUMNS if p in s)
        w.missing = tuple(p for p in READING_COLUMNS if p not in s)
        if not w.complete:
            later = set()
            for t, got in in_stay_params:
                if t > w.end_ms:
                    later |= got
            w.missing_later_in_stay = tuple(p for p in w.missing if p in later)
    delay = None if first_post is None else (first_post - adm_ms) / MS_MIN
    within = "No post-admission vital" if first_post is None else ("Yes" if delay <= FIRST_VITAL_TARGET_MIN else "No")
    vo = [r.vital_order for r in ordered if r.vital_order is not None]
    gap = bool(vo) and min(vo) > 1
    T = sum(1 for w in wins if w.timely_complete)
    if not verifiable:
        status = NOT_VERIFIABLE
    elif E == 0:
        status = NOT_DUE
    else:
        status = COMPLIANT if T == E else NON_COMPLIANT
    notes: List[str] = []
    if E == 0:
        notes.append("LOS shorter than one interval: no check is due (Not Due, excluded from the main denominator).")
    if admission:
        notes.append("%d admission-time record(s) treated as Initial Assessment, not a scheduled check." % admission)
    if fragment:
        notes.append("%d record(s) fall in the final partial interval (no due check under FLOOR)." % fragment)
    if outside:
        notes.append("%d record(s) outside the stay (before admission / after discharge) ignored for windows." % outside)
    if gap:
        notes.append("First VitalOrder is %d: possible sequence gap flagged for source review; windows are NOT shifted." % min(vo))
    if no_req:
        notes.append("%d row(s) without any valid mandatory parameter do not count as monitoring records." % no_req)
    res = VisitWindowResult(E, wins, len(ordered), admission, outside, fragment, no_req, first_post, delay, within,
                            machine, primary, dis, gap, status, notes)
    res.reason = _reason(res)
    return res
