"""Stage raw worksheet rows into a temporary SQLite database (streaming, bounded memory)."""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

from app.config import MACHINE_COLUMNS, MANDATORY_COLUMNS, READING_COLUMNS, SOURCE_COLUMNS
from app.validation.schema_mapper import (LEVEL_A, LEVEL_B, LEVEL_C, MappingResult, classify_header, map_headers,
                                          source_profile_signature)
import hashlib

from app.utils.ids import classify_identifiers
from app.excel.reader import (ExcelError, SheetInfo, discover_workbook, iter_sheet_rows,
                              load_shared_strings, open_zip)


@dataclass
class SheetSchema:
    sheet: SheetInfo
    header_row: int
    columns: Dict[str, int]                 # canonical field -> 1-based column index actually used
    mapping: Optional[MappingResult] = None
    data_rows: int = 0
    first_data_row: int = 0
    last_data_row: int = 0
    error_cells: int = 0
    precision_warnings: int = 0
    all_headers: Dict[str, int] = field(default_factory=dict)       # every text header -> column (first occurrence)
    dup_all_headers: List[str] = field(default_factory=list)
    profile: str = ""                                               # source-profile signature (header layout)

    # ---- convenience views over the mapping (kept for callers/tests that used the old attribute names)
    @property
    def missing_required(self) -> List[str]:
        return list(self.mapping.missing_required) if self.mapping else []

    @property
    def missing_optional(self) -> List[str]:
        return list(self.mapping.missing_optional) if self.mapping else []

    @property
    def duplicate_headers(self) -> List[str]:
        return [h for c in (self.mapping.collisions_blocking if self.mapping else []) for h in c.headers]

    @property
    def readings_available(self) -> bool:
        """Every mandatory parameter has a primary and/or machine (_M) source column."""
        return all(c in self.columns or c + "_M" in self.columns for c in READING_COLUMNS)

    @property
    def readings_missing(self) -> List[str]:
        return [c for c in READING_COLUMNS if c not in self.columns and c + "_M" not in self.columns]


ApprovalsFn = Optional[Callable[[str], Tuple[Dict[str, str], List[Tuple[str, str]]]]]


def detect_schema(rows_head: Sequence[Tuple[int, Dict[int, object]]], sheet: SheetInfo, scan_rows: int = 60,
                  approvals_fn: ApprovalsFn = None, overrides: Optional[Dict[str, str]] = None,
                  ignore: Optional[Sequence[str]] = None) -> Optional[SheetSchema]:
    """Find the header row by RECOGNISED headers (never by fixed column letters) and map them with the schema mapper.

    A row qualifies as the header row when at least 3 of its cells are recognised at level A/B (or are level-C candidates).
    """
    best = None
    for rnum, cells in rows_head[:scan_rows]:
        texts = {ci: v for ci, v in cells.items() if isinstance(v, str) and not isinstance(v, ExcelError)}
        hits = sum(1 for v in texts.values() if classify_header(v)[0] in (LEVEL_A, LEVEL_B, LEVEL_C))
        if hits >= 3 and (best is None or hits > best[0]):
            best = (hits, rnum, texts)
    if best is None:
        return None
    _hits, rnum, texts = best
    all_h: Dict[str, int] = {}
    dup_all: List[str] = []
    for ci in sorted(texts):
        if texts[ci] in all_h:
            dup_all.append(texts[ci])
        else:
            all_h[texts[ci]] = ci
    sig = source_profile_signature(texts.values())
    approvals, rejected = approvals_fn(sig) if approvals_fn else ({}, [])
    mp = map_headers(texts, approvals, overrides, rejected, ignore or ())
    return SheetSchema(sheet=sheet, header_row=rnum, columns=dict(mp.columns), mapping=mp, all_headers=all_h,
                       dup_all_headers=dup_all, profile=sig)


def workbook_date_system(path: str) -> str:
    return discover_workbook(path).date_system


def inspect_workbook(path: str, approvals_fn: ApprovalsFn = None, overrides: Optional[Dict[str, str]] = None,
                     ignore: Optional[Sequence[str]] = None) -> Tuple[List[SheetSchema], List[SheetInfo], List[SheetInfo]]:
    """Return (schema'd sheets, other non-raw sheets, all sheets) without scanning all rows."""
    info = discover_workbook(path)
    zf = open_zip(path)
    schemas: List[SheetSchema] = []
    others: List[SheetInfo] = []
    try:
        shared = load_shared_strings(zf)
        for sh in info.sheets:
            head: List[Tuple[int, Dict[int, object]]] = []
            for rnum, cells in iter_sheet_rows(zf, sh.part, shared):
                head.append((rnum, cells))
                if len(head) >= 60:
                    break
            sch = detect_schema(head, sh, approvals_fn=approvals_fn, overrides=overrides, ignore=ignore) if head else None
            if sch is None:
                others.append(sh)
            else:
                schemas.append(sch)
    finally:
        zf.close()
    return schemas, others, info.sheets


DDL = """
CREATE TABLE raw (
  sheet_idx INTEGER NOT NULL, rownum INTEGER NOT NULL,
  MRNo, VisitNo, adm_no, ER, Priority, Ward_Category, VitalOrder, MaxVitalOrder, CheckType,
  AdmissionTime, GapMeasuredFrom, VitalTime, GapMinutes, AllowedMinutes, IsLastSet,
  DISCHARGE_DATE, MinsToDischarge, LOS, RowResult, ComplianceCheck, VITAL_COMPLIANCE_VISIT,
  idflag INTEGER NOT NULL DEFAULT 0, kmr TEXT, kvn TEXT, rh INTEGER, dup INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (sheet_idx, rownum)
) WITHOUT ROWID;
"""


EXTRA_FIELDS = ("SiteAlt",) + tuple(READING_COLUMNS) + tuple(MACHINE_COLUMNS)       # staged in raw_extra when present in the source


def stage_sheets(path: str, schemas: Sequence[SheetSchema], db: sqlite3.Connection,
                 progress: Optional[Callable[[str, Optional[float]], None]] = None,
                 should_cancel: Optional[Callable[[], bool]] = None) -> Dict[int, int]:
    """Copy every data row of every schema'd sheet into ``raw`` under canonical column names (source -> canonical via the
    approved mapping). The five vital readings and the secondary site column (e.g. loc_code next to ER) go to ``raw_extra``.

    Values are stored exactly as read (numbers keep int/float type, strings stay strings).
    Error cells (#N/A ...) are stored as NULL and counted in ``SheetSchema.error_cells``.
    """
    db.executescript("DROP TABLE IF EXISTS raw;" + DDL)
    cols = list(SOURCE_COLUMNS)
    ins = "INSERT INTO raw VALUES (%s)" % ",".join("?" * (2 + len(cols) + 5))
    i_mr, i_vn = cols.index("MRNo"), cols.index("VisitNo")
    ex_ins = "INSERT INTO raw_extra VALUES (?,?,%s)" % ",".join("?" * len(EXTRA_FIELDS))
    db.execute("DROP TABLE IF EXISTS raw_extra")
    db.execute("CREATE TABLE raw_extra (sheet_idx INTEGER, rownum INTEGER, %s, PRIMARY KEY (sheet_idx, rownum)) WITHOUT ROWID"
               % ", ".join(EXTRA_FIELDS))
    zf = open_zip(path)
    counts: Dict[int, int] = {}
    try:
        shared = load_shared_strings(zf)
        for sch in schemas:
            idx = sch.sheet.index
            pos = [sch.columns.get(c) for c in cols]
            xpos: List[Optional[int]] = []
            for f in EXTRA_FIELDS:
                if f == "SiteAlt":
                    sec = sch.mapping.secondary.get("ER") if sch.mapping else None
                    xpos.append(sec[1] if sec else None)
                else:
                    xpos.append(sch.columns.get(f))
            has_extra = any(p is not None for p in xpos)
            xbatch: List[tuple] = []
            batch: List[tuple] = []
            n = first = last = errs = 0
            total_hint = _dim_rows(sch.sheet.dimension)
            for rnum, cells in iter_sheet_rows(zf, sch.sheet.part, shared):
                if rnum <= sch.header_row:
                    continue
                vals = [None if p is None else cells.get(p) for p in pos]
                xv = [None if p is None else cells.get(p) for p in xpos]
                if all(v is None for v in vals) and all(v is None for v in xv):
                    continue
                for i, v in enumerate(vals):
                    if isinstance(v, ExcelError):
                        vals[i] = None
                        errs += 1
                flag, kmr, kvn, prec = classify_identifiers(vals[i_mr], vals[i_vn])
                if prec:
                    sch.precision_warnings += 1
                rh = int.from_bytes(hashlib.blake2b(repr(vals + xv).encode("utf-8"), digest_size=8).digest(), "big") - (1 << 63)
                batch.append((idx, rnum, *vals, flag, kmr, kvn, rh, 0))
                if has_extra:
                    xbatch.append((idx, rnum, *[None if isinstance(v, ExcelError) else v for v in xv]))
                n += 1
                first = first or rnum
                last = rnum
                if len(batch) >= 20000:
                    db.executemany(ins, batch)
                    batch.clear()
                    if xbatch:
                        db.executemany(ex_ins, xbatch)
                        xbatch.clear()
                    if progress and total_hint:
                        progress("Reading worksheet '%s'" % sch.sheet.name, min(1.0, rnum / total_hint))
                    if should_cancel and should_cancel():
                        raise InterruptedError("cancelled")
            if batch:
                db.executemany(ins, batch)
            if xbatch:
                db.executemany(ex_ins, xbatch)
            db.commit()
            sch.data_rows, sch.first_data_row, sch.last_data_row, sch.error_cells = n, first, last, errs
            counts[idx] = n
    finally:
        zf.close()
    return counts


def _dim_rows(dim: Optional[str]) -> int:
    if not dim or ":" not in dim:
        return 0
    m = re.search(r"(\d+)$", dim.split(":")[1])
    return int(m.group(1)) if m else 0
