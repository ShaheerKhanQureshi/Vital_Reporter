"""Source-aware reconciliation of overlapping raw worksheets.

Record identity = the complete content of the 21 source columns (a stored 64-bit hash of the exact values).
The multiset of records of each worksheet is compared; records already supplied by an earlier worksheet are
marked ``dup=1`` so they are never counted twice. Repeated timestamps *within* one worksheet are legitimate and
are never removed (the multiset keeps every occurrence). Nothing is deleted from the staging table.
"""
from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Sequence

DISJOINT, IDENTICAL, CONTAINED, CONTAINS, PARTIAL = "disjoint", "identical", "fully contained in", "fully contains", "partially overlapping"


@dataclass
class SheetRelationship:
    sheet_a: str
    sheet_b: str
    relation: str                 # how B relates to A
    shared_records: int


@dataclass
class ReconcileResult:
    rows_per_sheet: Dict[int, int] = field(default_factory=dict)
    dup_rows_per_sheet: Dict[int, int] = field(default_factory=dict)
    kept_rows_per_sheet: Dict[int, int] = field(default_factory=dict)
    relationships: List[SheetRelationship] = field(default_factory=list)
    visits_split_across_sheets: int = 0
    conflicting_overlap_records: int = 0     # same visit + same VitalTime in two sheets but different content
    blocking_errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)


def reconcile_sheets(db: sqlite3.Connection, sheet_names: Dict[int, str]) -> ReconcileResult:
    res = ReconcileResult()
    idxs = sorted(sheet_names)
    counters: Dict[int, Counter] = {i: Counter() for i in idxs}
    for i, h in db.execute("SELECT sheet_idx, rh FROM raw"):
        counters[i][h] += 1
    for i in idxs:
        res.rows_per_sheet[i] = sum(counters[i].values())

    # pairwise relationship (later sheet B described relative to earlier sheet A)
    for ai, a in enumerate(idxs):
        for b in idxs[ai + 1:]:
            ca, cb = counters[a], counters[b]
            small, big = (ca, cb) if len(ca) <= len(cb) else (cb, ca)
            shared = sum(min(n, big[h]) for h, n in small.items() if h in big)
            na, nb = res.rows_per_sheet[a], res.rows_per_sheet[b]
            if shared == 0:
                rel = DISJOINT
            elif shared == na == nb:
                rel = IDENTICAL
            elif shared == nb:
                rel = CONTAINED
            elif shared == na:
                rel = CONTAINS
            else:
                rel = PARTIAL
            res.relationships.append(SheetRelationship(sheet_names[b], sheet_names[a], rel, shared))

    # mark duplicates: keep the first occurrence supplied by the earliest sheet (multiset union)
    seen_before: Counter = Counter()
    updates = []
    for i in idxs:
        running: Counter = Counter()
        for rownum, h in db.execute("SELECT rownum, rh FROM raw WHERE sheet_idx=? ORDER BY rownum", (i,)):
            running[h] += 1
            if running[h] <= seen_before[h]:
                updates.append((i, rownum))
        for h, n in running.items():
            if n > seen_before[h]:
                seen_before[h] = n
    db.executemany("UPDATE raw SET dup=1 WHERE sheet_idx=? AND rownum=?", updates)
    db.commit()
    for i in idxs:
        d = db.execute("SELECT COUNT(*) FROM raw WHERE sheet_idx=? AND dup=1", (i,)).fetchone()[0]
        res.dup_rows_per_sheet[i] = d
        res.kept_rows_per_sheet[i] = res.rows_per_sheet[i] - d

    if len(idxs) > 1:
        # visits whose retained records come from more than one worksheet
        res.visits_split_across_sheets = db.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY kmr,kvn HAVING COUNT(DISTINCT sheet_idx)>1)").fetchone()[0]
        # same visit + same VitalTime kept from two different sheets => identity cannot be proven
        res.conflicting_overlap_records = db.execute(
            "SELECT COUNT(*) FROM (SELECT 1 FROM raw WHERE dup=0 AND idflag IN (0,4) AND typeof(VitalTime) IN ('real','integer') "
            "GROUP BY kmr,kvn,VitalTime HAVING COUNT(DISTINCT sheet_idx)>1)").fetchone()[0]
        if res.conflicting_overlap_records:
            res.blocking_errors.append(
                "%d record(s) share visit and VitalTime across worksheets but differ in other columns; duplicate "
                "identity cannot be proven, so automatic reconciliation was blocked." % res.conflicting_overlap_records)
        if res.visits_split_across_sheets:
            res.warnings.append("%d visit(s) have records in more than one worksheet; the non-duplicate records were combined."
                                % res.visits_split_across_sheets)
    return res
