"""Ward classification and visit category assignment."""
from __future__ import annotations

from typing import Iterable, Optional, Tuple

from app.utils.ids import is_invalid_ward


def classify_ward(ward, keyword: str = "observation") -> Optional[str]:
    """'Non-Critical' if a valid ward name contains the keyword (case-insensitive), 'Critical' for any
    other valid ward, None for an invalid ward (NULL / 0 / empty / missing)."""
    if is_invalid_ward(ward):
        return None
    return "Non-Critical" if keyword.lower() in str(ward).lower() else "Critical"


def visit_category(wards: Iterable, keyword: str = "observation") -> Tuple[Optional[str], Optional[str], int, bool, str]:
    """Return (category, display_ward, distinct_valid_wards, has_invalid_ward, all_ward_values).

    Classification is case-insensitive but the displayed values are the EXACT source strings (never lower-cased,
    trimmed or otherwise altered). Documented October rule for visits with several valid wards: Critical if ANY
    valid ward is Critical, otherwise Non-Critical. A single invalid ward row invalidates the whole visit.
    display_ward = first Critical ward value in source order when present, else the first ward value;
    all_ward_values = every distinct exact source value joined with " | " (source order).
    """
    seen = []            # (exact value, classification)
    norm = set()
    invalid = False
    for w in wards:
        c = classify_ward(w, keyword)
        if c is None:
            invalid = True
            continue
        exact = w if isinstance(w, str) else str(w)
        if exact not in [x[0] for x in seen]:
            seen.append((exact, c))
        norm.add(exact.strip().casefold())
    if invalid or not seen:
        return None, None, len(norm), invalid, ""
    allv = " | ".join(x[0] for x in seen)
    crit = [n for n, c in seen if c == "Critical"]
    if crit:
        return "Critical", crit[0], len(norm), False, allv
    return "Non-Critical", seen[0][0], len(norm), False, allv
