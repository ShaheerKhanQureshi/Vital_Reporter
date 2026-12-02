"""Synthetic fixture helpers (all patient identifiers are synthetic)."""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from openpyxl import Workbook

from app.config import SOURCE_COLUMNS

T0 = datetime(2026, 10, 5, 8, 0, 0)


def rec(mrno=900000001, visit=1, er="ASH", pri=2, ward="Peads Resus", adm=T0, vital=None, dis=None, adm_no=7001, **extra):
    d = dict(MRNo=mrno, VisitNo=visit, adm_no=adm_no, ER=er, Priority=pri, Ward_Category=ward, AdmissionTime=adm,
             VitalTime=vital, DISCHARGE_DATE=dis)
    d.update(extra)
    return d


def visit_rows(minutes, los_minutes, **kw):
    """One record per vital at admission + minutes (list), discharge after los_minutes."""
    adm = kw.pop("adm", T0)
    dis = adm + timedelta(minutes=los_minutes)
    return [rec(adm=adm, vital=adm + timedelta(minutes=m), dis=dis, **kw) for m in minutes]


def make_workbook(path, sheets, extra_headers=(), header_row=2, extra_sheets=None, epoch1904=False, columns=None, rename=None):
    """sheets: list of (name, rows, state). Header in ``header_row`` starting at column B.

    ``columns``  list of canonical/extra keys to write (default: the 21 source columns + extra_headers).
    ``rename``   canonical key -> header text actually written (e.g. {"MRNo": "MR_No", "ER": "loc_code"}).
    Row dicts are keyed by canonical key, whatever header text is written."""
    wb = Workbook()
    if epoch1904:
        from openpyxl.utils.datetime import CALENDAR_MAC_1904
        wb.epoch = CALENDAR_MAC_1904
    wb.remove(wb.active)
    headers = list(columns) if columns is not None else list(SOURCE_COLUMNS) + list(extra_headers)
    rename = rename or {}
    for name, rows, state in sheets:
        ws = wb.create_sheet(name)
        for j, h in enumerate(headers):
            ws.cell(row=header_row, column=2 + j, value=rename.get(h, h))
        for i, r in enumerate(rows):
            for j, h in enumerate(headers):
                v = r.get(h)
                if v is not None:
                    ws.cell(row=header_row + 1 + i, column=2 + j, value=v)
        ws.sheet_state = state
    for name, vals in (extra_sheets or []):
        ws = wb.create_sheet(name)
        for i, row in enumerate(vals):
            for j, v in enumerate(row):
                ws.cell(row=1 + i, column=1 + j, value=v)
    wb.save(path)


def analyze(sheets, month=10, year=2026, extra_headers=(), cfg=None, extra_sheets=None, header_row=2, epoch1904=False,
            columns=None, rename=None, approvals=None, overrides=None, policies=None):
    """Write a synthetic workbook, then stage -> reconcile -> calculate. Returns (analysis, reconcile_result, path)."""
    import sqlite3
    import tempfile
    from app.config import DEFAULT_CONFIG, READING_COLUMNS
    from app.services.analysis import build_visits
    from app.services.reconcile import reconcile_sheets
    from app.services.staging import inspect_workbook, stage_sheets, workbook_date_system
    d = tempfile.mkdtemp()
    p = os.path.join(d, "t.xlsx")
    make_workbook(p, sheets, extra_headers=extra_headers, extra_sheets=extra_sheets, header_row=header_row, epoch1904=epoch1904,
                  columns=columns, rename=rename)
    fn = (lambda sig: (approvals or {}, [])) if approvals else None
    schemas, _o, _a = inspect_workbook(p, fn, overrides)
    db = sqlite3.connect(":memory:")
    stage_sheets(p, schemas, db)
    rec = reconcile_sheets(db, {s.sheet.index: s.sheet.name for s in schemas})
    sets = all(sc.readings_available for sc in schemas)
    alt = any(sc.mapping and "ER" in sc.mapping.secondary for sc in schemas)
    an = build_visits(db, year, month, cfg or DEFAULT_CONFIG, date_system=workbook_date_system(p), sets_available=sets, site_alt_present=alt)
    return an, rec, p


def one(an, mrno=900000001, visit="1"):
    return next(v for v in an.visits if v.mrno == str(mrno) and v.visitno == str(visit))
