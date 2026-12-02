"""Excel-serial timestamp handling in exact integer milliseconds."""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Any, Optional

EXCEL_EPOCH = datetime(1899, 12, 30)       # correct for all serials after 1900-03-01
MS_PER_DAY = 86_400_000
MAX_SERIAL = 2_958_465                     # 9999-12-31


DAYS_1904_OFFSET = 1462                    # 1904-01-01 is serial 1462 of the 1900 system (epoch 1899-12-30)
MIN_SERIAL_1900 = 61                       # 1900-03-01; earlier serials sit in the Excel 1900 leap-year defect zone
EPOCH_1900, EPOCH_1904 = "1900", "1904"


def serial_to_ms(v: Any, resolution_ms: int = 1, date_system: str = EPOCH_1900) -> Optional[int]:
    """Convert an Excel date serial to integer milliseconds since the Excel epoch.

    Returns None for anything that is not a plausible date serial (text such as 'NULL', booleans,
    NaN, zero/negative, absurdly large). No timezone conversion is ever applied.
    """
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    if not math.isfinite(v):
        return None
    if date_system == EPOCH_1904:
        v = v + DAYS_1904_OFFSET            # normalise to the 1900 system; all internal ms use the 1899-12-30 epoch
    if v < MIN_SERIAL_1900 or v > MAX_SERIAL:
        return None
    ms = int(round(v * MS_PER_DAY))
    if resolution_ms > 1:
        ms = int(round(ms / resolution_ms)) * resolution_ms
    return ms


def ms_to_serial(ms: int, date_system: str = EPOCH_1900) -> float:
    """Serial in the workbook's own date system (the report is merged into the source package, which keeps its epoch)."""
    d = ms / MS_PER_DAY
    return d - DAYS_1904_OFFSET if date_system == EPOCH_1904 else d


def ms_to_datetime(ms: int) -> datetime:
    return EXCEL_EPOCH + timedelta(milliseconds=ms)


def datetime_to_ms(dt: datetime) -> int:
    d = dt - EXCEL_EPOCH
    return (d.days * 86400 + d.seconds) * 1000 + d.microseconds // 1000


def month_bounds_ms(year: int, month: int):
    """Inclusive start / inclusive end (last millisecond) of a calendar month."""
    start = datetime(year, month, 1)
    nxt = datetime(year + (month == 12), (month % 12) + 1, 1)
    return datetime_to_ms(start), datetime_to_ms(nxt) - 1
