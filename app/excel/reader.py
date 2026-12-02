"""Streaming, read-only OOXML (.xlsx) reader.

Design goals
------------
* Never load a whole worksheet in memory (source workbooks are >150 MB).
* Never evaluate formulas, macros or embedded content: only cached ``<v>`` values are read.
* Defend against unsafe ZIP content (zip-bombs, path traversal).
* Keep the source values untouched: numbers keep their exact text, strings are returned as-is.
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple

try:  # lxml is faster; the stdlib parser is an acceptable fallback.
    from lxml import etree as ET  # type: ignore
    _HAS_LXML = True
except Exception:  # pragma: no cover
    import xml.etree.ElementTree as ET  # type: ignore
    _HAS_LXML = False

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_M = "{%s}" % NS_MAIN

MAX_UNCOMPRESSED_BYTES = 12 * 1024 ** 3      # absolute ceiling for the package
MAX_COMPRESSION_RATIO = 60.0                  # per-member decompression-bomb guard
MAX_MEMBERS = 5000

_COL_RE = re.compile(r"^([A-Z]+)(\d+)$")


class WorkbookError(Exception):
    """Raised for unreadable / unsafe workbooks (message is safe to show in the GUI)."""


@dataclass
class SheetInfo:
    name: str
    state: str                  # visible | hidden | veryHidden
    part: str                   # zip member path
    dimension: Optional[str] = None
    index: int = 0


@dataclass
class WorkbookInfo:
    path: str
    sheets: List[SheetInfo] = field(default_factory=list)
    shared_strings_count: int = 0
    date_system: str = "1900"          # "1900" or "1904" (workbookPr date1904)


def col_to_index(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n


def index_to_col(idx: int) -> str:
    s = ""
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def check_zip_safety(zf: zipfile.ZipFile) -> None:
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise WorkbookError("The file contains an unexpected number of internal parts and was rejected.")
    total = 0
    for i in infos:
        name = i.filename
        if name.startswith("/") or ".." in name.replace("\\", "/").split("/"):
            raise WorkbookError("The file contains unsafe internal paths and was rejected.")
        total += i.file_size
        if i.compress_size > 0 and i.file_size / i.compress_size > MAX_COMPRESSION_RATIO and i.file_size > 50 * 1024 * 1024:
            raise WorkbookError("The file has an abnormal compression ratio and was rejected.")
    if total > MAX_UNCOMPRESSED_BYTES:
        raise WorkbookError("The file is too large when decompressed and was rejected.")


def open_zip(path: str) -> zipfile.ZipFile:
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise WorkbookError("The selected file is not a valid .xlsx workbook.") from exc
    check_zip_safety(zf)
    if "xl/workbook.xml" not in zf.namelist():
        raise WorkbookError("The selected file is not a valid .xlsx workbook (workbook.xml missing).")
    return zf


def _safe_parser_kwargs() -> dict:
    if _HAS_LXML:
        return {"resolve_entities": False, "no_network": True, "huge_tree": True}
    return {}


def discover_workbook(path: str) -> WorkbookInfo:
    """List worksheets (including hidden ones) without reading any cell data."""
    zf = open_zip(path)
    try:
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        rels = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        rel_target: Dict[str, str] = {}
        for r in rels:
            tgt = r.get("Target", "")
            if tgt.startswith("/"):
                tgt = tgt[1:]
            elif not tgt.startswith("xl/"):
                tgt = "xl/" + tgt
            rel_target[r.get("Id", "")] = tgt
        info = WorkbookInfo(path=path)
        pr = wb.find(_M + "workbookPr")
        if pr is not None and (pr.get("date1904") or "").lower() in ("1", "true"):
            info.date_system = "1904"
        sheets_el = wb.find(_M + "sheets")
        for i, s in enumerate(sheets_el if sheets_el is not None else []):
            rid = s.get("{%s}id" % NS_REL)
            part = rel_target.get(rid or "", "")
            if not part or part not in zf.namelist():
                raise WorkbookError("Worksheet '%s' could not be located inside the workbook." % s.get("name"))
            si = SheetInfo(name=s.get("name") or "", state=s.get("state", "visible"), part=part, index=i)
            with zf.open(part) as fh:
                head = fh.read(6000).decode("utf-8", "replace")
            m = re.search(r'<dimension ref="([^"]+)"', head)
            si.dimension = m.group(1) if m else None
            info.sheets.append(si)
        return info
    finally:
        zf.close()


def load_shared_strings(zf: zipfile.ZipFile) -> List[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    out: List[str] = []
    with zf.open("xl/sharedStrings.xml") as fh:
        for _ev, el in ET.iterparse(fh, tag=_M + "si", **_safe_parser_kwargs()):
            out.append("".join((t.text or "") for t in el.iter(_M + "t")))
            el.clear()
    return out


def _parse_number(text: str) -> Any:
    """Return int for plain integer text, else float. Never lossy for integers."""
    if text and text.lstrip("-").isdigit():
        return int(text)
    return float(text)


def iter_sheet_rows(zf: zipfile.ZipFile, part: str, shared: List[str]) -> Iterator[Tuple[int, Dict[int, Any]]]:
    """Yield ``(row_number, {column_index: value})`` for every non-empty row.

    Values: ``str`` for strings, ``int``/``float`` for numbers, ``bool`` for booleans and
    ``ExcelError`` instances for error cells. Formulas are never evaluated; only the cached
    value is read. Cell style information is intentionally ignored here (see ``date_styles``).
    """
    with zf.open(part) as fh:
        for _ev, row in ET.iterparse(fh, tag=_M + "row", **_safe_parser_kwargs()):
            rnum = int(row.get("r"))
            cells: Dict[int, Any] = {}
            auto_col = 0
            for c in row:
                ref = c.get("r")
                if ref:
                    m = _COL_RE.match(ref)
                    ci = col_to_index(m.group(1)) if m else auto_col + 1
                else:
                    ci = auto_col + 1
                auto_col = ci
                t = c.get("t")
                v = c.find(_M + "v")
                if t == "inlineStr":
                    is_el = c.find(_M + "is")
                    val: Any = "".join((x.text or "") for x in is_el.iter(_M + "t")) if is_el is not None else None
                elif v is None or v.text is None:
                    continue
                elif t == "s":
                    idx = int(v.text)
                    val = shared[idx] if 0 <= idx < len(shared) else None
                elif t in ("str",):
                    val = v.text
                elif t == "b":
                    val = v.text == "1"
                elif t == "e":
                    val = ExcelError(v.text)
                else:
                    try:
                        val = _parse_number(v.text)
                    except ValueError:
                        val = ExcelError("#VALUE!")
                if val is not None:
                    cells[ci] = val
            row.clear()
            if _HAS_LXML:
                while row.getprevious() is not None:
                    del row.getparent()[0]
            if cells:
                yield rnum, cells


class ExcelError(str):
    """Marker type for error cells such as #N/A."""
