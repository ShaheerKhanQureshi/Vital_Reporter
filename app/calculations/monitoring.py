"""Report 1 per-visit monitoring calculation (pure, deterministic, integer-millisecond arithmetic).

Algorithm (October methodology, verified against every one of the 80,339 reference visits):

* LOS            = discharge - admission                       (exact ms; never the source LOS)
* Expected       = floor(LOS / interval)                       (a vital due exactly on the boundary is required)
* Actual         = count of valid raw VitalTime records        (duplicates and out-of-stay records included)
* In-stay vital  = admission < VitalTime <= discharge          (a timestamp equal to admission never counts)
* Timely         = in-stay vitals whose gap from the previous in-stay vital (first: from admission) <= interval
* Late interval  = any such gap, or the final gap to discharge, strictly greater than the interval
* Missing/Late   = min(expected, max(expected - timely, sum(ceil(gap/interval) - 1 for each late interval)))
* Compliant      = timely >= expected AND there is no late interval (all-or-nothing); expected = 0 visits are
                   Compliant when no interval is violated (documented October baseline).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence


@dataclass(frozen=True)
class MonitoringResult:
    los_ms: int
    interval_min: int
    expected: int
    actual: int
    timely: int
    missing_late: int
    compliant: bool
    late_intervals: int            # number of gaps (incl. final gap) strictly above the interval
    final_gap_late: bool
    at_admission: int              # raw vitals exactly at AdmissionTime
    before_admission: int          # raw vitals strictly before AdmissionTime
    after_discharge: int           # raw vitals strictly after DISCHARGE_DATE
    in_stay: int
    duplicate_in_stay: int         # in-stay vitals with the same timestamp as the previous in-stay vital
    timely_flags: tuple            # per in-stay vital (chronological): True if timely


def compute_monitoring(adm_ms: int, dis_ms: int, vital_ms: Sequence[int], interval_min: int) -> MonitoringResult:
    if dis_ms < adm_ms:
        raise ValueError("negative LOS must be filtered before calling compute_monitoring")
    iv = interval_min * 60_000
    los = dis_ms - adm_ms
    expected = los // iv
    ordered = sorted(vital_ms)
    prev = adm_ms
    timely = 0
    bad: List[int] = []
    at_adm = before = after = dups = in_stay = 0
    flags: List[bool] = []
    for t in ordered:
        if t < adm_ms:
            before += 1
            continue
        if t == adm_ms:
            at_adm += 1
            continue
        if t > dis_ms:
            after += 1
            continue
        in_stay += 1
        gap = t - prev
        if gap == 0:
            dups += 1
        if gap <= iv:
            timely += 1
            flags.append(True)
        else:
            bad.append(gap)
            flags.append(False)
        prev = t
    final_gap = dis_ms - prev
    final_late = final_gap > iv
    if final_late:
        bad.append(final_gap)
    slots = sum((g - 1) // iv for g in bad)            # == ceil(g / iv) - 1 for integer g >= 1
    missing = min(expected, max(expected - timely, slots))
    compliant = timely >= expected and not bad
    return MonitoringResult(los, interval_min, expected, len(ordered), timely, missing, compliant,
                            len(bad), final_late, at_adm, before, after, in_stay, dups, tuple(flags))
