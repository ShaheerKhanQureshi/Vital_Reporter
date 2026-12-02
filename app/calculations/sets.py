"""Vital-set completeness (final approved definition).

ONE COMPLETE VITAL SET = one recorded vital-check record in which all five measurements are present and valid:
HRate, RRate, Temp, Saturation and BloodPressure (systolic/diastolic, e.g. ``120/80``).

Reading validity (completeness only - no clinical normal ranges are invented):
* HRate, RRate, Temp, Saturation: a finite number (int/float or a plain decimal string) strictly greater than 0.
* BloodPressure: text ``<systolic>/<diastolic>`` (optional spaces around the slash), both positive finite numbers.
  ``10//76``, ``120/``, ``/80``, ``0/80``, ``120/0``, blank, a bare number: all incomplete. Malformed text is never repaired.
* Blank, known null placeholders, zero, negative, non-numeric and non-finite values are missing/invalid.

Record identity and duplicates
* One source row with a valid VitalTime is one record. Rows of one visit sharing the same millisecond timestamp are
  collapsed: identical readings -> one record (duplicate counted); differing readings -> ONE record that is marked
  incomplete + conflicting (never merged field-by-field, never "best of").
* Only in-stay records (admission < VitalTime <= discharge) can serve a required check; records at/before admission or
  after discharge are counted and reported separately.

Event matching (one actual record serves at most one required check)
* Required checks are k = 1..E where E = FLOOR(LOS / interval)  (identical to the monitoring engine).
* Required check k is served by the k-th in-stay record in chronological order. A surplus record (index > E) is shown in
  the recorded counts but can never replace an incomplete / late / missing required check, and an early extra record
  does not shift obligations onto later records: obligations are positional.
* Timeliness of each record comes from the unchanged monitoring engine (gap from previous in-stay record, first from
  admission, <= interval).

Metrics (all kept separate)
* recorded_checks      in-stay records after duplicate collapse          * complete_recorded / incomplete_recorded (of those)
* complete_timely      required checks served by a complete AND timely record
* complete_required    required checks served by a complete record  == numerator of "Complete / Expected" (capped at E by construction)
* missing_required     required checks with no record                   * late_required: served by a late record
* Set status: E == 0 -> "Not Applicable";  else Compliant only when complete_required == E (all-or-nothing).
* Combined status: Compliant only when the monitoring status is Compliant AND the set status is Compliant or Not Applicable.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.calculations.monitoring import MonitoringResult, compute_monitoring
from app.config import READING_COLUMNS
from app.utils.ids import is_null_placeholder

_DEC = re.compile(r"^\+?\d+(?:\.\d+)?$")
_BP = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*$")


def parse_reading(v: Any) -> Optional[float]:
    """Positive finite number for HRate/RRate/Temp/Saturation, else None. The original value is never altered."""
    if v is None or isinstance(v, bool) or is_null_placeholder(v):
        return None
    if isinstance(v, (int, float)):
        return float(v) if math.isfinite(v) and v > 0 else None
    if isinstance(v, str):
        t = v.strip()
        if not _DEC.match(t):
            return None
        f = float(t)
        return f if math.isfinite(f) and f > 0 else None
    return None


def parse_blood_pressure(v: Any) -> Optional[Tuple[float, float]]:
    if v is None or isinstance(v, bool) or is_null_placeholder(v) or not isinstance(v, str):
        return None
    m = _BP.match(v)
    if not m:
        return None
    s, d = float(m.group(1)), float(m.group(2))
    return (s, d) if s > 0 and d > 0 and math.isfinite(s) and math.isfinite(d) else None


def invalid_readings(values: Dict[str, Any]) -> Tuple[str, ...]:
    """Names of the five readings that are missing/invalid in one record (empty tuple == complete set)."""
    bad = []
    for name in READING_COLUMNS:
        v = values.get(name)
        ok = parse_blood_pressure(v) is not None if name == "BloodPressure" else parse_reading(v) is not None
        if not ok:
            bad.append(name)
    return tuple(bad)


@dataclass
class VitalRecord:
    time_ms: int
    missing: Tuple[str, ...] = ()
    conflicting: bool = False
    duplicates: int = 0

    @property
    def complete(self) -> bool:
        return not self.missing and not self.conflicting


def build_records(raw: Sequence[Tuple[int, Dict[str, Any]]]) -> List[VitalRecord]:
    """raw: (time_ms, readings dict) per source row. Collapses same-timestamp rows as documented above."""
    by_t: Dict[int, List[Dict[str, Any]]] = {}
    for t, vals in raw:
        by_t.setdefault(t, []).append(vals)
    out: List[VitalRecord] = []
    for t in sorted(by_t):
        rows = by_t[t]
        sigs = {tuple(repr(r.get(n)) for n in READING_COLUMNS) for r in rows}
        if len(sigs) == 1:
            out.append(VitalRecord(t, invalid_readings(rows[0]), False, len(rows) - 1))
        else:
            miss = tuple(sorted({n for r in rows for n in invalid_readings(r)}))
            out.append(VitalRecord(t, miss, True, len(rows) - 1))
    return out


@dataclass
class SetVisitResult:
    expected: int
    recorded_checks: int
    complete_recorded: int
    incomplete_recorded: int
    complete_required: int
    complete_timely: int
    missing_required: int
    late_required: int
    surplus_records: int
    outside_stay_records: int
    duplicate_rows: int
    conflicting_records: int
    status: str                      # Compliant | Non-Compliant | Not Applicable
    monitoring: MonitoringResult
    combined: str                    # Compliant | Non-Compliant
    notes: List[str] = field(default_factory=list)

    @property
    def applicable(self) -> bool:
        return self.expected > 0

    @property
    def ratio_text(self) -> str:
        return "%d / %d" % (self.complete_required, self.expected)

    @property
    def completion(self) -> Optional[float]:
        return None if self.expected == 0 else self.complete_required / self.expected


def compute_set_compliance(adm_ms: int, dis_ms: int, interval_min: int, records: Sequence[VitalRecord]) -> SetVisitResult:
    recs = sorted(records, key=lambda r: r.time_ms)
    mon = compute_monitoring(adm_ms, dis_ms, [r.time_ms for r in recs], interval_min)
    in_stay = [r for r in recs if adm_ms < r.time_ms <= dis_ms]
    outside = len(recs) - len(in_stay)
    E = mon.expected
    complete_rec = sum(1 for r in in_stay if r.complete)
    comp_req = comp_timely = late = 0
    for k in range(min(E, len(in_stay))):
        r = in_stay[k]
        timely = mon.timely_flags[k]
        if r.complete:
            comp_req += 1
            comp_timely += bool(timely)
        if not timely:
            late += 1
    missing = max(0, E - len(in_stay))
    surplus = max(0, len(in_stay) - E)
    if E == 0:
        status = "Not Applicable"
    else:
        status = "Compliant" if comp_req == E else "Non-Compliant"
    combined = "Compliant" if (mon.compliant and status in ("Compliant", "Not Applicable")) else "Non-Compliant"
    notes: List[str] = []
    if E == 0:
        notes.append("No required check was due (LOS shorter than one interval): set completion is Not Applicable.")
    if surplus:
        notes.append("%d surplus record(s) beyond the %d required are shown but cannot replace a missing, late or incomplete required check." % (surplus, E))
    if outside:
        notes.append("%d record(s) at/before admission or after discharge are not counted toward required checks." % outside)
    dups = sum(r.duplicates for r in recs)
    conf = sum(1 for r in recs if r.conflicting)
    if dups:
        notes.append("%d duplicate-timestamp row(s) collapsed into their record." % dups)
    if conf:
        notes.append("%d timestamp(s) carry conflicting readings: treated as an incomplete record, not merged." % conf)
    return SetVisitResult(E, len(in_stay), complete_rec, len(in_stay) - complete_rec, comp_req, comp_timely, missing, late,
                          surplus, outside, dups, conf, status, mon, combined, notes)
