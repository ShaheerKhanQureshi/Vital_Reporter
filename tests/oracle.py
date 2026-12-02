"""Independent oracle for the monitoring rules.

Deliberately shares NO code with app/calculations: it uses datetime/timedelta objects, a due-time simulation and
loops instead of integer-millisecond arithmetic and closed-form formulas. It encodes the rules as written in the
specification / October methodology text, so agreement between the two implementations is meaningful.
"""
from datetime import timedelta


def oracle(adm, dis, vitals, interval_min):
    iv = timedelta(minutes=interval_min)
    # expected: count whole intervals that fit in the stay (due times adm+iv, adm+2iv, ... <= discharge)
    expected, due = 0, adm + iv
    while due <= dis:
        expected += 1
        due += iv
    in_stay = sorted(v for v in vitals if adm < v <= dis)
    # checkpoints: admission, every in-stay vital, discharge. A gap larger than one interval is a violation.
    checkpoints = [adm] + in_stay + [dis]
    timely, late_gaps, missed_slots = 0, 0, 0
    for prev, cur in zip(checkpoints, checkpoints[1:]):
        gap = cur - prev
        if gap > iv:
            late_gaps += 1
            # simulate due times falling strictly inside the silent period
            m, t = 0, prev + iv
            while t < cur:
                m += 1
                t += iv
            missed_slots += m
    # timely vitals: in-stay vitals reached within one interval of their predecessor (admission for the first)
    for prev, cur in zip(checkpoints[:-1], checkpoints[1:-1]):
        if cur - prev <= iv:
            timely += 1
    # a final gap is only the last checkpoint pair; when there are no in-stay vitals it is admission -> discharge
    missing = min(expected, max(expected - timely, missed_slots, 0))
    compliant = timely >= expected and late_gaps == 0
    return {"expected": expected, "actual": len(vitals), "timely": timely, "missing_late": missing,
            "compliant": compliant, "late_intervals": late_gaps}
