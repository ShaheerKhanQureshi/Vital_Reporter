"""Identifier / value normalisation helpers. Pure functions, no I/O."""
from __future__ import annotations

import math
import re
from typing import Any, Optional, Tuple

from app.config import NULL_PLACEHOLDERS, SOURCE_COLUMNS

# idflag values stored in the staging table
ID_OK = 0
ID_BAD_MRNO = 1
ID_BAD_VISITNO = 2
ID_HEADER_ROW = 3
ID_TEXT_VISITNO = 4      # VisitNo is non-numeric text (e.g. 'CMC'): retained exactly as in the source and flagged


def is_null_placeholder(v: Any) -> bool:
    if v is None:
        return True
    if isinstance(v, bool):
        return False
    if isinstance(v, str):
        return v.strip().lower() in NULL_PLACEHOLDERS
    return False


def is_invalid_ward(v: Any) -> bool:
    """NULL / 0 / empty / missing / recognised null placeholder."""
    if is_null_placeholder(v):
        return True
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == 0
    if isinstance(v, str) and v.strip() in ("0", "0.0"):
        return True
    return False


def normalize_mrno(v: Any) -> Tuple[Optional[str], bool]:
    """Return (canonical text, precision_warning). Never goes through float for ints/strings."""
    if is_null_placeholder(v) or isinstance(v, bool):
        return None, False
    if isinstance(v, int):
        return str(v), False
    if isinstance(v, float):
        if not math.isfinite(v) or v != int(v):
            return None, False
        return str(int(v)), abs(v) >= 1e15          # >15 digits cannot be trusted as a double
    s = str(v).strip()
    return (s or None), False


def normalize_visitno(v: Any) -> Optional[str]:
    """Numeric VisitNo -> canonical digits. Non-numeric text is NOT handled here (see classify_identifiers)."""
    if is_null_placeholder(v) or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return str(v) if v > 0 else None
    if isinstance(v, float):
        return str(int(v)) if math.isfinite(v) and v == int(v) and v > 0 else None
    s = str(v).strip()
    return s if s.isdigit() and int(s) > 0 else None


def classify_identifiers(mrno: Any, visitno: Any) -> Tuple[int, Optional[str], Optional[str], bool]:
    """Return (idflag, kmr, kvn, precision_warning)."""
    if isinstance(mrno, str) and mrno.strip() in SOURCE_COLUMNS:
        return ID_HEADER_ROW, None, None, False
    kmr, prec = normalize_mrno(mrno)
    if kmr is None:
        return ID_BAD_MRNO, None, None, prec
    kvn = normalize_visitno(visitno)
    if kvn is None:
        # Non-numeric text (e.g. 'CMC') is a source value, not a missing one: keep it verbatim as the visit
        # identifier and flag it. Placeholders, zero/negative and fractional numbers remain invalid.
        if isinstance(visitno, str) and not is_null_placeholder(visitno) and not visitno.strip().replace(".", "", 1).lstrip("-").isdigit():
            return ID_TEXT_VISITNO, kmr, visitno.strip(), prec
        return ID_BAD_VISITNO, kmr, None, prec
    return ID_OK, kmr, kvn, prec


_PRIORITY_TEXT = re.compile(r"^(?:[Pp]([123])|([123])(?:\.0+)?)$")
VALID_PRIORITIES = (1, 2, 3)


def parse_priority(v: Any) -> Optional[int]:
    """Normalise a source Priority to 1, 2 or 3, or None when it is not a recognised representation.

    Recognised: 1 / 1.0 / "1" / "1.0" / "P1" / "p1" / " P1 " (same for 2 and 3). Everything else - blanks, null
    placeholders, booleans, fractions (1.5), unsupported numbers (0, 4), arbitrary text ("PX", "high") and malformed
    text ("P 1", "P1.0", "P-1") - returns None. It is NEVER converted to a default priority; the caller must treat
    None as an unresolved value that needs review.
    """
    if is_null_placeholder(v) or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        if not math.isfinite(v) or v != int(v):
            return None
        return int(v) if int(v) in VALID_PRIORITIES else None
    if not isinstance(v, str):
        return None
    m = _PRIORITY_TEXT.match(v.strip())
    if not m:
        return None
    return int(m.group(1) or m.group(2))


def priority_format(v: Any) -> str:
    """Label the *representation* of a Priority value (for the preflight scan). Pure; no side effects."""
    if is_null_placeholder(v):
        return "blank"
    if isinstance(v, bool):
        return "boolean (unsupported)"
    p = parse_priority(v)
    if isinstance(v, int):
        return "number (integer)" if p else "number (unsupported)"
    if isinstance(v, float):
        return "number (decimal, whole)" if p else "number (unsupported)"
    if isinstance(v, str):
        t = v.strip()
        if p and t[:1] in ("P", "p"):
            return "text P-prefixed (P1/P2/P3)"
        if p:
            return "text number"
        return "unrecognised text"
    return "unsupported type"


def priority_token(v: Any) -> str:
    """Short printable token for an unrecognised Priority (value-only; never patient data). Capped in length."""
    if v is None:
        return "(blank)"
    t = str(v).strip()
    return (t[:24] + "...") if len(t) > 24 else (t or "(blank)")


def clean_text(v: Any) -> Optional[str]:
    if is_null_placeholder(v):
        return None
    return str(v).strip()
