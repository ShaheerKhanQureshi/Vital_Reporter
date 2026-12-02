"""Package-level OOXML merge.

The generated report sheets (created by XlsxWriter in a small side workbook) are injected into a copy of the
source package. Every unchanged source part (raw worksheets, shared strings, themes ...) is copied byte for byte
(recompressed, same content; CRC32 is verified afterwards). Only these parts are rewritten:
``[Content_Types].xml``, ``xl/workbook.xml``, ``xl/_rels/workbook.xml.rels``, ``xl/styles.xml`` (styles are
APPENDED, never changed) and ``docProps/app.xml``. ``xl/calcChain.xml`` is dropped (Excel rebuilds it).
Only a previously generated report sheet of the same name is replaced; unrelated worksheets are untouched.
"""
from __future__ import annotations

import copy
import os
import posixpath
import re
import zipfile
from typing import Callable, Dict, List, Optional, Set, Tuple

from lxml import etree

from app.excel.reader import NS_MAIN, NS_REL, check_zip_safety

NS_PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_CT = "http://schemas.openxmlformats.org/package/2006/content-types"
M = "{%s}" % NS_MAIN
CT_SHEET = "application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"
CT_DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
CT_CHART = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
REL_SHEET = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
REL_DRAWING = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/drawing"
REL_CHART = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart"
REL_CALC = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/calcChain"

_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


def _x(data: bytes):
    return etree.fromstring(data, _PARSER)


def _ser(root) -> bytes:
    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", standalone=True)


def _resolve(base_part: str, target: str) -> str:
    if target.startswith("/"):
        return target[1:]
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_part), target))


def _rels_path(part: str) -> str:
    d, f = posixpath.split(part)
    return posixpath.join(d, "_rels", f + ".rels")


# ------------------------------------------------------------------------------------------------ styles
def merge_styles(src_xml: bytes, new_xml: bytes):
    src, new = _x(src_xml), _x(new_xml)

    def child(root, tag, create_before=None):
        el = root.find(M + tag)
        if el is None:
            el = etree.Element(M + tag)
            el.set("count", "0")
            if create_before:
                for t in create_before:
                    ref = root.find(M + t)
                    if ref is not None:
                        ref.addprevious(el)
                        break
                else:
                    root.append(el)
            else:
                root.insert(0, el)
        return el

    # numFmts
    s_nf = child(src, "numFmts", ["fonts"])
    used = [int(e.get("numFmtId")) for e in s_nf]
    next_id = max([163] + used) + 1
    nf_map: Dict[int, int] = {}
    existing_codes = {e.get("formatCode"): int(e.get("numFmtId")) for e in s_nf}
    n_nf = new.find(M + "numFmts")
    if n_nf is not None:
        for e in n_nf:
            old = int(e.get("numFmtId"))
            code = e.get("formatCode")
            if code in existing_codes:
                nf_map[old] = existing_codes[code]
                continue
            ne = copy.deepcopy(e)
            ne.set("numFmtId", str(next_id))
            s_nf.append(ne)
            existing_codes[code] = next_id
            nf_map[old] = next_id
            next_id += 1
    s_nf.set("count", str(len(s_nf)))

    offs = {}
    for tag in ("fonts", "fills", "borders"):
        s_el, n_el = child(src, tag), new.find(M + tag)
        offs[tag] = len(s_el)
        if n_el is not None:
            for e in n_el:
                s_el.append(copy.deepcopy(e))
        s_el.set("count", str(len(s_el)))
    s_xfs, n_xfs = child(src, "cellXfs", ["cellStyles", "dxfs", "tableStyles"]), new.find(M + "cellXfs")
    xf_off = len(s_xfs)
    for e in n_xfs:
        ne = copy.deepcopy(e)
        ne.set("fontId", str(int(ne.get("fontId", "0")) + offs["fonts"]))
        ne.set("fillId", str(int(ne.get("fillId", "0")) + offs["fills"]))
        ne.set("borderId", str(int(ne.get("borderId", "0")) + offs["borders"]))
        nid = int(ne.get("numFmtId", "0"))
        if nid >= 164:
            ne.set("numFmtId", str(nf_map.get(nid, 0)))
        ne.set("xfId", "0")
        for k in ("applyFont", "applyFill", "applyBorder"):
            ne.set(k, "1")
        s_xfs.append(ne)
    s_xfs.set("count", str(len(s_xfs)))
    s_dx = child(src, "dxfs", ["tableStyles", "colors", "extLst"])
    dxf_off = len(s_dx)
    n_dx = new.find(M + "dxfs")
    if n_dx is not None:
        for e in n_dx:
            s_dx.append(copy.deepcopy(e))
    s_dx.set("count", str(len(s_dx)))
    return _ser(src), xf_off, dxf_off


_RE_S = re.compile(rb'(<c [^>]*?\bs=")(\d+)(")')
_RE_ROWS = re.compile(rb'(<row [^>]*?\bs=")(\d+)(")')
_RE_COL = re.compile(rb'(<col [^>]*?\bstyle=")(\d+)(")')
_RE_DXF = re.compile(rb'(dxfId=")(\d+)(")')


def _shift(m, off):
    return m.group(1) + str(int(m.group(2)) + off).encode() + m.group(3)


def restyle_sheet_stream(zin_fh, zout_fh, xf_off: int, dxf_off: int) -> None:
    """Stream a sheet XML, shifting style / dxf indices. Chunks are cut at row boundaries."""
    carry = b""
    while True:
        chunk = zin_fh.read(8 * 1024 * 1024)
        buf = carry + chunk
        if not chunk:
            cut = len(buf)
        else:
            cut = buf.rfind(b"</row>")
            if cut < 0:
                carry = buf
                continue
            cut += 6
        part, carry = buf[:cut], buf[cut:]
        part = _RE_S.sub(lambda m: _shift(m, xf_off), part)
        part = _RE_ROWS.sub(lambda m: _shift(m, xf_off), part)
        part = _RE_COL.sub(lambda m: _shift(m, xf_off), part)
        part = _RE_DXF.sub(lambda m: _shift(m, dxf_off), part)
        zout_fh.write(part)
        if not chunk:
            break


# ------------------------------------------------------------------------------------------------ merge
def _read_workbook(zf: zipfile.ZipFile):
    wb = _x(zf.read("xl/workbook.xml"))
    rels = _x(zf.read("xl/_rels/workbook.xml.rels"))
    rid_target = {r.get("Id"): _resolve("xl/workbook.xml", r.get("Target")) for r in rels}
    sheets = []
    for s in wb.find(M + "sheets"):
        rid = s.get("{%s}id" % NS_REL)
        sheets.append((s.get("name"), rid, rid_target.get(rid)))
    return wb, rels, sheets


def _owned_parts(zf: zipfile.ZipFile, sheet_part: str) -> Set[str]:
    """Sheet part + parts reachable only through the sheet's relationships (drawings, charts, tables ...)."""
    out = {sheet_part}
    names = set(zf.namelist())
    stack = [sheet_part]
    while stack:
        p = stack.pop()
        rp = _rels_path(p)
        if rp in names:
            out.add(rp)
            for r in _x(zf.read(rp)):
                if r.get("TargetMode") == "External":
                    continue
                t = _resolve(p, r.get("Target"))
                if t in names and t not in out:
                    out.add(t)
                    stack.append(t)
    return out


def merge_report_sheets(src_path: str, parts_path: str, out_path: str,
                        progress: Optional[Callable[[str, Optional[float]], None]] = None,
                        should_cancel: Optional[Callable[[], bool]] = None,
                        compresslevel: int = 3, remove_extra: Optional[List[str]] = None) -> Dict[str, object]:
    """Write ``out_path`` = copy of ``src_path`` + the sheets of ``parts_path`` (replacing same-named sheets).

    Returns a summary dict (added / replaced sheet names, copied / removed parts).
    """
    tmp_out = out_path + ".partial"
    zs = zipfile.ZipFile(src_path)
    zn = zipfile.ZipFile(parts_path)
    check_zip_safety(zs)
    try:
        s_wb, s_rels, s_sheets = _read_workbook(zs)
        n_wb, n_rels, n_sheets = _read_workbook(zn)
        new_names = [n for n, _r, _p in n_sheets]
        remove_names = set(new_names) | set(remove_extra or [])          # same-named + stale continuation sheets of a previous run
        removed_sheet_names = [n for n, _r, _p in s_sheets if n in remove_names]
        remove_parts: Set[str] = {"xl/calcChain.xml"}
        for n, rid, part in s_sheets:
            if n in remove_names:
                remove_parts |= _owned_parts(zs, part)
        # parts still referenced by a kept sheet must not be removed
        for n, rid, part in s_sheets:
            if n not in remove_names:
                remove_parts -= (_owned_parts(zs, part) - {part, _rels_path(part)})
        # ---- styles
        styles, xf_off, dxf_off = merge_styles(zs.read("xl/styles.xml"), zn.read("xl/styles.xml"))
        # ---- naming of new parts
        existing = set(zs.namelist())
        sheet_nums = [int(m.group(1)) for p in existing for m in [re.match(r"xl/worksheets/sheet(\d+)\.xml$", p)] if m]
        next_sheet = max(sheet_nums + [0]) + 1
        new_part_map: Dict[str, str] = {}
        for i, (n, rid, part) in enumerate(n_sheets):
            new_part_map[part] = "xl/worksheets/sheet%d.xml" % (next_sheet + i)
        # drawings / charts of the new package
        new_names_all = zn.namelist()
        for p in new_names_all:
            if re.match(r"xl/drawings/drawing\d+\.xml$", p):
                new_part_map[p] = re.sub(r"/drawing(\d+)\.xml$", r"/drawing_cl\1.xml", p)
            elif re.match(r"xl/charts/chart\d+\.xml$", p):
                new_part_map[p] = re.sub(r"/chart(\d+)\.xml$", r"/chart_cl\1.xml", p)

        def new_rels_rewrite(part_old: str, data: bytes) -> bytes:
            root = _x(data)
            for r in root:
                t_abs = _resolve(part_old, r.get("Target"))
                if t_abs in new_part_map:
                    new_abs = new_part_map[t_abs]
                    new_owner = new_part_map.get(part_old, part_old)
                    r.set("Target", posixpath.relpath(new_abs, posixpath.dirname(new_owner)))
            return _ser(root)

        # ---- workbook.xml
        wb = copy.deepcopy(s_wb)
        sheets_el = wb.find(M + "sheets")
        old_order = [(s.get("name")) for s in sheets_el]
        for s in list(sheets_el):
            if s.get("name") in remove_names:
                sheets_el.remove(s)
        kept_names = [s.get("name") for s in sheets_el]
        rels = copy.deepcopy(s_rels)
        for r in list(rels):
            tgt = _resolve("xl/workbook.xml", r.get("Target"))
            if tgt in remove_parts or r.get("Type") == REL_CALC:
                rels.remove(r)
        used_rids = {r.get("Id") for r in rels}
        n = 1
        max_sheet_id = max([int(s.get("sheetId")) for s in sheets_el] + [0])
        added: List[Tuple[str, str]] = []
        for i, (name, rid, part) in enumerate(n_sheets):
            while "rId%d" % n in used_rids:
                n += 1
            new_rid = "rId%d" % n
            used_rids.add(new_rid)
            el = etree.SubElement(sheets_el, M + "sheet")
            el.set("name", name)
            el.set("sheetId", str(max_sheet_id + 1 + i))
            el.set("{%s}id" % NS_REL, new_rid)
            re_ = etree.SubElement(rels, "{%s}Relationship" % NS_PKG)
            re_.set("Id", new_rid)
            re_.set("Type", REL_SHEET)
            re_.set("Target", posixpath.relpath(new_part_map[part], "xl"))
            added.append((name, new_part_map[part]))
        final_order = [s.get("name") for s in sheets_el]
        # definedNames: renumber localSheetId for kept sheets, drop those of replaced sheets, add new ones
        dn = wb.find(M + "definedNames")
        if dn is None:
            dn = etree.Element(M + "definedNames")
            sheets_el.addnext(dn)
        for d in list(dn):
            lid = d.get("localSheetId")
            if lid is None:
                continue
            nm = old_order[int(lid)]
            if nm in remove_names:
                dn.remove(d)
            else:
                d.set("localSheetId", str(final_order.index(nm)))
        n_dn = n_wb.find(M + "definedNames")
        if n_dn is not None:
            n_order = [s[0] for s in n_sheets]
            for d in n_dn:
                lid = d.get("localSheetId")
                if lid is None:
                    continue
                nd = copy.deepcopy(d)
                nd.set("localSheetId", str(final_order.index(n_order[int(lid)])))
                dn.append(nd)
        if len(dn) == 0:
            wb.remove(dn)
        else:
            dn[:] = sorted(dn, key=lambda e: (e.get("name"), int(e.get("localSheetId") or -1)))
        # ---- content types
        ct = _x(zs.read("[Content_Types].xml"))
        for o in list(ct):
            if o.tag == "{%s}Override" % NS_CT and o.get("PartName", "")[1:] in remove_parts:
                ct.remove(o)
        for part_old, part_new in new_part_map.items():
            o = etree.SubElement(ct, "{%s}Override" % NS_CT)
            o.set("PartName", "/" + part_new)
            o.set("ContentType", CT_SHEET if "worksheets" in part_new else CT_DRAWING if "drawings" in part_new else CT_CHART)
        app = (b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<Properties xmlns="http://schemas.openxmlformats.org/'
               b'officeDocument/2006/extended-properties"><Application>Microsoft Excel</Application></Properties>')

        rewritten = {"[Content_Types].xml": _ser(ct), "xl/workbook.xml": _ser(wb),
                     "xl/_rels/workbook.xml.rels": _ser(rels), "xl/styles.xml": styles, "docProps/app.xml": app}
        copied, total = 0, len(zs.infolist())
        with zipfile.ZipFile(tmp_out, "w", zipfile.ZIP_DEFLATED, compresslevel=compresslevel, allowZip64=True) as zo:
            for zi in zs.infolist():
                if should_cancel and should_cancel():
                    raise InterruptedError("cancelled")
                if zi.filename in remove_parts:
                    continue
                if zi.filename in rewritten:
                    zo.writestr(zi.filename, rewritten[zi.filename])
                    continue
                ni = zipfile.ZipInfo(zi.filename, zi.date_time)
                ni.compress_type = zipfile.ZIP_DEFLATED
                ni.external_attr = zi.external_attr
                with zs.open(zi) as fin, zo.open(ni, "w", force_zip64=True) as fout:
                    while True:
                        b = fin.read(4 * 1024 * 1024)
                        if not b:
                            break
                        fout.write(b)
                copied += 1
                if progress:
                    progress("Copying original worksheets", copied / total)
            for part_old, part_new in new_part_map.items():
                if "worksheets" in part_new:
                    ni = zipfile.ZipInfo(part_new, (2026, 1, 1, 0, 0, 0))
                    ni.compress_type = zipfile.ZIP_DEFLATED
                    with zn.open(part_old) as fin, zo.open(ni, "w", force_zip64=True) as fout:
                        restyle_sheet_stream(fin, fout, xf_off, dxf_off)
                else:
                    zo.writestr(part_new, zn.read(part_old))
            for part_old in list(new_part_map):
                rp = _rels_path(part_old)
                if rp in zn.namelist():
                    zo.writestr(_rels_path(new_part_map[part_old]), new_rels_rewrite(part_old, zn.read(rp)))
        os.replace(tmp_out, out_path)
        return {"added": added, "replaced": removed_sheet_names, "removed_parts": sorted(remove_parts),
                "copied_parts": copied}
    except BaseException:
        if os.path.exists(tmp_out):
            os.remove(tmp_out)
        raise
    finally:
        zs.close()
        zn.close()
