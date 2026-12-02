"""End-to-end generation: inspect -> recognise schema -> stage (once) -> reconcile -> profile -> gate -> calculate -> write ->
verify -> publish. The management workbook is a NEW standalone file (three sheets per month); the source is never modified."""
from __future__ import annotations

import calendar
import hashlib
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Dict, List, Optional, Tuple

from app.config import CONFIG_VERSION, DEFAULT_CONFIG, ENGINE_VERSION, READING_COLUMNS, ReportConfig
from app.excel.reader import WorkbookError, discover_workbook
from app.excel.report_writer import EXCEL_MAX_ROWS, ReportMeta, _Cancelled, generated_name_pattern, write_management_workbook
from app.excel.verify import verify_output
from app.services.analysis import Analysis, Cancelled, build_visits
from app.services.reconcile import ReconcileResult, reconcile_sheets
from app.services.staging import ApprovalsFn, SheetSchema, inspect_workbook, stage_sheets
from app.validation.assistant import (BLOCK, REVIEW, Issue, build_issues, diagnose_zero_eligible, readiness, scan_staged)

log = logging.getLogger("clvcr.generate")
Progress = Optional[Callable[[str, Optional[float]], None]]

# Step names shown by the GUI (one per stage emitted below)
STEPS = ["Inspect workbook", "Recognize source schema", "Profile data quality", "Resolve mapping issues", "Validate reporting month",
         "Build eligible visits", "Calculate monitoring compliance", "Calculate set completeness", "Generate management workbook",
         "Verify calculations and workbook", "Publish completed report"]


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Inspection:
    ok: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    info: List[str] = field(default_factory=list)
    sheets: List[dict] = field(default_factory=list)
    schemas: List[SheetSchema] = field(default_factory=list)
    existing_reports: List[str] = field(default_factory=list)
    date_system: str = "1900"


def inspect_input(path: str, year: Optional[int] = None, month: Optional[int] = None, approvals_fn: ApprovalsFn = None,
                  overrides: Optional[Dict[str, str]] = None, ignore: Optional[List[str]] = None) -> Inspection:
    """Header-level inspection only (fast). Mapping problems that a reviewer can resolve are reported as warnings;
    only genuinely missing mandatory data is an error."""
    try:
        schemas, others, all_sheets = inspect_workbook(path, approvals_fn, overrides, ignore)
        date_system = discover_workbook(path).date_system
    except WorkbookError as exc:
        return Inspection(ok=False, errors=[str(exc)])
    except Exception as exc:
        log.error("inspect failed: %s", type(exc).__name__)
        return Inspection(ok=False, errors=["The workbook is damaged or uses an unsupported structure and could not be read. No calculation was performed."])
    ins = Inspection(ok=True, date_system=date_system)
    pattern = generated_name_pattern(month) if month else None
    raw: List[SheetSchema] = []
    for s in schemas:
        if pattern and pattern.match(s.sheet.name):
            ins.existing_reports.append(s.sheet.name)
            continue
        raw.append(s)
    ins.schemas = raw
    for s in all_sheets:
        sc = next((r for r in raw if r.sheet.name == s.name), None)
        role = "raw data" if sc else ("previous report (ignored)" if s.name in ins.existing_reports else "other (ignored)")
        ins.sheets.append({"name": s.name, "state": s.state, "dimension": s.dimension, "role": role, "header_row": sc.header_row if sc else None})
    if not raw:
        ins.errors.append("No worksheet containing the source columns (MRNo, VisitNo, ...) was found. No compliance calculation was performed.")
    for sc in raw:
        mp = sc.mapping
        reviewable = bool(mp.pending_conditional or mp.unknown)       # a reviewer may still map one of these columns
        for c in mp.missing_required:
            if reviewable:
                ins.warnings.append('Required field "%s" is not mapped in worksheet "%s": review the candidate column(s) in the Data Validation Assistant.' % (c, sc.sheet.name))
            else:
                ins.errors.append('Required source field "%s" was not found in worksheet "%s". No compliance calculation was performed.' % (c, sc.sheet.name))
        for col in mp.collisions_blocking:
            ins.warnings.append('Worksheet "%s": headers %s all map to %s - review required.' % (sc.sheet.name, ", ".join(col.headers), col.canonical))
        for m in mp.pending_conditional:
            ins.warnings.append('Worksheet "%s": "%s" may be %s but this needs authorised confirmation.' % (sc.sheet.name, m.header, m.canonical))
        for m in mp.unknown:
            ins.info.append('Column "%s" in "%s" was not recognised (ignored unless mapped by a reviewer).' % (m.header, sc.sheet.name))
        if sc.sheet.state != "visible":
            ins.info.append('Worksheet "%s" is hidden; it is still read and reconciled.' % sc.sheet.name)
        if sc.readings_missing:
            ins.info.append('Worksheet "%s": mandatory parameter source(s) not present: %s.' % (sc.sheet.name, ", ".join(sc.readings_missing)))
    ins.ok = not ins.errors
    return ins


@dataclass
class GenerationResult:
    status: str                      # completed | partial | needs_review | failed | cancelled
    message: str
    output_path: Optional[str] = None
    analysis: Optional[Analysis] = None
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    verification: List[tuple] = field(default_factory=list)
    reconcile: Optional[ReconcileResult] = None
    timings: Dict[str, float] = field(default_factory=dict)
    sheets: Dict[str, str] = field(default_factory=dict)
    issues: List[dict] = field(default_factory=list)
    diagnostics: List[str] = field(default_factory=list)


def default_output_name(year: int, month: int) -> str:
    return "ChildLife_Vital_Compliance_%04d_%02d.xlsx" % (year, month)


def publish_atomic(staged: str, dest: str) -> None:
    """Copy a verified file next to the destination and rename it into place (atomic on the same volume)."""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    if os.path.exists(dest):
        with open(dest, "r+b"):          # PermissionError when Excel holds it open on Windows
            pass
    part = dest + ".partial"
    try:
        shutil.copyfile(staged, part)
        os.replace(part, dest)
    except BaseException:
        _rm(part)
        raise


LOCKED_MESSAGE = ("The output workbook is currently open in Excel or locked. Please close the existing report in Excel, "
                  "then select Retry or Save As (choose another file name).")


# ----------------------------------------------------------------------------------------------------------------------
@dataclass
class Prepared:
    ins: Inspection
    db: sqlite3.Connection
    rec: ReconcileResult
    stats: dict
    issues: List[Issue]
    names: Dict[int, str]
    sha: str
    fingerprint: str
    reused: bool
    sets_available: bool
    sets_reason: str
    site_alt_present: bool
    timings: Dict[str, float]


def _fingerprint(sha: str, schemas: List[SheetSchema]) -> str:
    parts = [sha, ENGINE_VERSION]
    for sc in schemas:
        sec = sc.mapping.secondary if sc.mapping else {}
        parts.append(json.dumps([sc.sheet.name, sc.header_row, sorted(sc.columns.items()), sorted(sec.items())], default=str))
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def prepare(input_path: str, stage_db_path: str, approvals_fn: ApprovalsFn = None, overrides: Optional[Dict[str, str]] = None,
            policies: Optional[Dict[str, bool]] = None, year: Optional[int] = None, month: Optional[int] = None,
            progress: Progress = None, should_cancel: Optional[Callable[[], bool]] = None, ignore: Optional[List[str]] = None) -> Prepared:
    """Steps 1-4 (inspect, recognise, profile, resolve): fully scan the workbook ONCE into the staging database and compute
    the validation findings. A matching staged database from an earlier preflight is reused instead of re-reading the file."""
    def prog(stage, frac=None):
        if progress:
            progress(stage, frac)
        if should_cancel and should_cancel():
            raise Cancelled()

    timings: Dict[str, float] = {}
    prog("Inspect workbook", 0.0)
    ins = inspect_input(input_path, year, month, approvals_fn, overrides, ignore)
    if not ins.ok:
        raise _Invalid(ins)
    prog("Recognize source schema", 1.0)
    sha = file_sha256(input_path)
    fp = _fingerprint(sha, ins.schemas)
    reused = False
    db = sqlite3.connect(stage_db_path)
    db.execute("PRAGMA journal_mode=OFF")
    db.execute("PRAGMA synchronous=OFF")
    try:
        row = db.execute("SELECT v FROM meta WHERE k='fingerprint'").fetchone()
        reused = bool(row and row[0] == fp and db.execute("SELECT COUNT(*) FROM raw").fetchone()[0] >= 0)
    except sqlite3.Error:
        reused = False
    t = time.time()
    if not reused:
        stage_sheets(input_path, ins.schemas, db, progress=lambda s, f: prog("Profile data quality", f), should_cancel=should_cancel)
        db.execute("CREATE INDEX IF NOT EXISTS ix_key ON raw(kmr, kvn, VitalTime)")
        db.execute("DROP TABLE IF EXISTS meta")
        db.execute("CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT)")
        db.commit()
    timings["staging_seconds"] = round(time.time() - t, 1)
    names = {s.sheet.index: s.sheet.name for s in ins.schemas}
    prog("Profile data quality", None)
    t = time.time()
    rec = reconcile_sheets(db, names)
    db.execute("INSERT OR REPLACE INTO meta VALUES ('fingerprint', ?)", (fp,))
    db.commit()
    stats = scan_staged(db, ins.date_system, names)
    timings["profile_seconds"] = round(time.time() - t, 1)
    prog("Resolve mapping issues", None)
    issues = build_issues(ins.schemas, stats, names, policies or {})
    # worksheet overlap that needs a human look
    for r in rec.relationships:
        if r.shared_records and r.relation not in ("disjoint",):
            issues.append(Issue("overlap-%s-%s" % (r.sheet_a, r.sheet_b), "auto", "sheet_overlap", "Overlapping worksheets",
                                '"%s" is %s "%s"' % (r.sheet_a, r.relation, r.sheet_b), "Shared records are counted once. Review the identified overlap before the report is finalised.",
                                rows=r.shared_records, sheets=[r.sheet_a, r.sheet_b], resolved=True, resolution="Duplicates counted once"))
    for e in rec.blocking_errors:
        issues.append(Issue("reconcile-block", BLOCK, "reconciliation_conflict", "Worksheet reconciliation blocked", "", e,
                            why="Duplicate identity cannot be proven, so records cannot be combined automatically.", actions=["Change file", "Cancel generation"]))
    have_all = all(sc.readings_available for sc in ins.schemas)
    reason = ""
    if not have_all:
        miss = sorted({m for sc in ins.schemas if sc.readings_missing for m in sc.readings_missing})
        reason = "required reading field(s) absent: %s" % ", ".join(miss)
    alt = any(sc.mapping and "ER" in sc.mapping.secondary for sc in ins.schemas)
    return Prepared(ins, db, rec, stats, issues, names, sha, fp, reused, have_all, reason, alt, timings)


class _Invalid(Exception):
    def __init__(self, ins: Inspection):
        self.ins = ins


def _src_text(ps) -> str:
    if not ps:
        return "n/a"
    t = ps["total"]
    return "Machine %s | Primary fallback %s | Missing %s | Primary/machine disagreements %s (readings across the whole file)" % tuple(format(t[k], ",") for k in ("machine", "primary", "missing", "disagree"))


def dashboard(p: Prepared) -> List[dict]:
    st, ins = p.stats, p.ins
    def has(c):
        return all(c in sc.columns for sc in ins.schemas)
    def how(c):
        lv = {sc.mapping.applied_levels.get(c, "") for sc in ins.schemas if sc.mapping}
        return "Verified" if lv <= {"A", ""} else ("Verified (approved alias/profile)" if all(not x.startswith("C") or "approved" in x for x in lv) else "Requires approval")
    pend_c = any(sc.mapping.pending_conditional for sc in ins.schemas)
    missing_req = sorted({m for sc in ins.schemas for m in sc.mapping.missing_required})
    crit = sum(1 for i in p.issues if i.category == BLOCK and not i.resolved)
    warn = sum(1 for i in p.issues if i.category == REVIEW and not i.resolved)
    unk = [t for t in st["priority_tokens"] if t["normalized"] is None]
    pv = st["priority_visits"]
    rows = [
        {"item": "Source file", "result": "Detected (%s)" % ins.sheets[0]["name"] if ins.sheets else "Detected", "status": "ok"},
        {"item": "Worksheets", "result": "; ".join("%s (%s rows)" % (n, format(st["rows"].get(i, {}).get("rows", 0), ",")) for i, n in sorted(p.names.items())), "status": "ok"},
        {"item": "Reporting months", "result": ", ".join("%s (%s visits)" % (m["label"], format(m["visits"], ",")) for m in st["months"].values()) or "None found", "status": "ok" if st["months"] else "bad"},
        {"item": "MRNo mapping", "result": how("MRNo") if has("MRNo") else "Missing", "status": "ok" if has("MRNo") else "bad"},
        {"item": "VisitNo mapping", "result": how("VisitNo") if has("VisitNo") else "Missing", "status": "ok" if has("VisitNo") else "bad"},
        {"item": "Site mapping", "result": how("ER") if has("ER") else "Missing", "status": "ok" if has("ER") else "bad"},
        {"item": "Admission mapping", "result": ("Requires approval" if pend_c else how("AdmissionTime")) if (has("AdmissionTime") or pend_c) else "Missing",
         "status": "review" if pend_c else ("ok" if has("AdmissionTime") else "bad")},
        {"item": "Priority formats", "result": ("P1 %s | P2 %s | P3 %s visits%s" % (format(pv.get("P1", 0), ","), format(pv.get("P2", 0), ","), format(pv.get("P3", 0), ","),
                                          "; UNKNOWN: %s" % ", ".join("%s (%d rows)" % (t["token"], t["rows"]) for t in unk[:4]) if unk else "")),
         "status": "review" if unk else "ok"},
        {"item": "Monitoring source fields", "result": "Complete" if not missing_req else "Incomplete: " + ", ".join(missing_req), "status": "ok" if not missing_req else "bad"},
        {"item": "Five mandatory parameter sources (primary and/or machine _M)", "result": "Available" if p.sets_available else "Missing (%s) - main compliance Not Verifiable" % p.sets_reason, "status": "ok" if p.sets_available else "warn"},
        {"item": "Parameter source readings (machine-first)", "result": _src_text(st.get("parameter_sources")), "status": "ok"},
        {"item": "Critical errors", "result": str(crit), "status": "ok" if not crit else "bad"},
        {"item": "Warnings (open review items)", "result": str(warn), "status": "ok" if not warn else "review"},
        {"item": "Scan type", "result": "Complete scan of %s rows (not a sample)%s" % (format(st["rows_total"], ","), "; staged data reused" if p.reused else ""), "status": "ok"},
    ]
    r = readiness(p.issues)
    rows.append({"item": "Ready to generate", "result": r, "status": {"Yes": "ok", "Needs Review": "review", "No": "bad"}[r]})
    return rows


def preflight_payload(p: Prepared, input_name: str) -> dict:
    r = readiness(p.issues)
    st = p.stats
    return {"status": "preflight", "ready": r, "dashboard": dashboard(p), "issues": [_issue_dict(i) for i in p.issues],
            "months": [{"key": k, **v} for k, v in st["months"].items()], "latest_vital": st.get("latest_vital"),
            "sheets": [{"index": i, "name": n, **st["rows"].get(i, {})} for i, n in sorted(p.names.items())],
            "priority": st["priority"], "priority_tokens": st["priority_tokens"], "priority_visits": st["priority_visits"], "ward": st["ward"],
            "timestamps": st["timestamps"], "sets_available": p.sets_available, "sets_reason": p.sets_reason, "scan": st["scan"],
            "profiles": sorted({sc.profile for sc in p.ins.schemas}), "file_sha256": p.sha, "reused_stage": p.reused, "timings": p.timings,
            "parameter_sources": st.get("parameter_sources"), "columns": column_screen(p),
            "source_columns": [{"sheet": sc.sheet.name, "profile": sc.profile,
                                "mapping": [{"header": m.header, "level": m.level, "canonical": m.canonical, "note": m.note, "suggestions": m.suggestions} for m in sc.mapping.matches]}
                               for sc in p.ins.schemas]}


def column_screen(p: "Prepared") -> List[dict]:
    """One row per detected source header: mapping, role, whether approval is needed, whether it may be ignored."""
    from app.config import MACHINE_COLUMNS, MANDATORY_COLUMNS
    from app.validation.schema_mapper import PROTECTED_FROM_IGNORE
    out = []
    for sc in p.ins.schemas:
        mp = sc.mapping
        pend = {m.header for m in mp.pending_conditional}
        alt = {m.header for m in mp.alternates}
        ign = {m.header for m in mp.ignored}
        used = {h: c for c, h in mp.used_headers.items()}
        for m in mp.matches:
            h = m.header
            canon = used.get(h) or m.canonical
            if h in ign:
                role, action = ("Ignored (known glucose field - not a mandatory parameter)" if m.level == "I" else "Ignored by reviewer"), "ignored"
            elif h in pend:
                role, action = "Needs approval (conditional mapping)", "approve"
            elif h in alt:
                role, action = "Alternate candidate for an already-mapped field (not used)", "info"
            elif h in used:
                role = "Mandatory" if canon in MANDATORY_COLUMNS else ("Mandatory parameter source" if canon in tuple(READING_COLUMNS) + tuple(MACHINE_COLUMNS) else "Optional")
                action = "mapped"
            elif m.level == "D":
                role, action = "Unknown - review", "review"
            else:
                role, action = "Not used (collision / unresolved)", "review"
            out.append({"sheet": sc.sheet.name, "header": h, "canonical": canon if h in used or h in pend else None, "level": m.level, "role": role,
                        "action": action, "mandatory": canon in MANDATORY_COLUMNS if canon else False,
                        "approval_required": h in pend, "profile_approved": "approved" in mp.applied_levels.get(canon or "", "") ,
                        "ignorable": (canon not in PROTECTED_FROM_IGNORE) if canon else True, "suggestions": m.suggestions})
    return out


def _issue_dict(i: Issue) -> dict:
    d = dict(i.__dict__)
    d["open_blocking"] = i.open_blocking
    return d


# ----------------------------------------------------------------------------------------------------------------------
def generate_month(p: Prepared, input_path: str, output_path: str, year: int, month: int, work_dir: str,
                   cutoff: Optional[datetime] = None, cfg: ReportConfig = DEFAULT_CONFIG, progress: Progress = None,
                   should_cancel: Optional[Callable[[], bool]] = None, row_limit: int = EXCEL_MAX_ROWS,
                   policies: Optional[Dict[str, bool]] = None, registry=None) -> GenerationResult:
    def cancelled() -> bool:
        return bool(should_cancel and should_cancel())

    def prog(stage, frac=None):
        if progress:
            progress(stage, frac)
        if cancelled():
            raise Cancelled()

    timings = dict(p.timings)
    t_all = time.time()
    policies = policies or {}
    mlabel = "%s %d" % (calendar.month_name[month], year)
    gate = [i for i in p.issues if i.open_blocking]
    if p.rec.blocking_errors:
        return GenerationResult("failed", p.rec.blocking_errors[0], errors=p.rec.blocking_errors, reconcile=p.rec, issues=[_issue_dict(i) for i in p.issues])
    if gate:
        msg = "%d data issue(s) need review before this report can be generated: %s." % (len(gate), "; ".join(i.title for i in gate[:4]))
        _audit(registry, "generation_blocked", p, year, month, policies, "needs_review", {"open_issues": [i.kind for i in gate]})
        return GenerationResult("needs_review", msg, reconcile=p.rec, issues=[_issue_dict(i) for i in p.issues])

    prog("Validate reporting month", 0.0)
    key = "%04d-%02d" % (year, month)
    if key not in p.stats["months"]:
        diag = ["No visit in this file has a valid admission timestamp in %s. Months found: %s." % (
            mlabel, ", ".join(m["label"] for m in p.stats["months"].values()) or "none")]
        return GenerationResult("failed", "The selected reporting month (%s) does not exist in this file. No report was produced." % mlabel,
                                diagnostics=diag, issues=[_issue_dict(i) for i in p.issues], reconcile=p.rec)
    prog("Build eligible visits", 0.0)
    an = build_visits(p.db, year, month, cfg, date_system=p.ins.date_system, sets_available=p.sets_available, site_alt_present=p.site_alt_present,
                      cutoff_ms=None if cutoff is None else _dt_ms(cutoff), progress=lambda s, f: prog("Build eligible visits", f), should_cancel=should_cancel)
    timings.update(an.timings)
    prog("Calculate monitoring compliance", 1.0)
    prog("Calculate set completeness", 1.0 if p.sets_available else None)
    if not p.sets_available:
        an.set_status, an.set_message = "unavailable", p.sets_reason
    if an.total_visits == 0:
        diag = diagnose_zero_eligible(an.counts, mlabel, p.stats["months"])
        _audit(registry, "generation_failed", p, year, month, policies, "failed", {"reason": "zero eligible visits", "counts": dict(an.counts)})
        return GenerationResult("failed", "No eligible visits were found for %s although %s source rows were scanned. No report was produced; this is "
                                "NOT a successful reconciliation. See the diagnostic below." % (mlabel, format(p.stats["rows_total"], ",")),
                                analysis=an, reconcile=p.rec, diagnostics=diag, issues=[_issue_dict(i) for i in p.issues])
    if not an.reconciled:
        fails = [n for n, ok, _d in an.reconciliation if not ok]
        return GenerationResult("failed", "Reconciliation failed (%s); the report was not published." % "; ".join(fails), analysis=an, reconcile=p.rec)

    used = [p.names[i] for i in sorted(p.names) if p.rec.kept_rows_per_sheet.get(i, 0) > 0]
    unused = [p.names[i] for i in sorted(p.names) if p.rec.kept_rows_per_sheet.get(i, 0) == 0]
    notes = ["%s is %s %s." % (r.sheet_a, r.relation, r.sheet_b) + (" (%d shared records, counted once)" % r.shared_records if r.shared_records else "") for r in p.rec.relationships]
    warnings = list(p.ins.warnings) + list(p.rec.warnings)
    schema_notes = []
    for sc in p.ins.schemas:
        for m in sc.mapping.matches:
            if m.canonical and sc.columns.get(m.canonical) == m.col and m.header != m.canonical:
                schema_notes.append('%s: "%s" -> %s (level %s)' % (sc.sheet.name, m.header, m.canonical, sc.mapping.applied_levels.get(m.canonical, m.level)))
    policy_notes = []
    if policies.get("exclude_unknown_priority") and an.counts["visits_excluded_unknown_priority"]:
        policy_notes.append("%d visit(s) with an unrecognised Priority excluded under reviewer-approved policy." % an.counts["visits_excluded_unknown_priority"])
    if policies.get("exclude_site_conflicts") and an.counts["visits_excluded_site_column_conflict"]:
        policy_notes.append("%d visit(s) with conflicting ER / loc_code excluded under reviewer-approved policy." % an.counts["visits_excluded_site_column_conflict"])
    if p.ins.date_system == "1904":
        warnings.append("The source uses the Excel 1904 date system; timestamps were converted exactly (serial + 1,462 days). The management workbook uses the standard 1900 system.")
    if an.counts["rows_text_visitno"]:
        warnings.append("%d row(s) / %d visit(s) have a non-numeric text VisitNo (e.g. 'CMC'); retained exactly and scored under MRNo + VisitNo (%d eligible, flagged)."
                        % (an.counts["rows_text_visitno"], an.counts["visits_text_visitno_scanned"], an.counts["visits_text_visitno_eligible"]))
    if an.counts["visits_invalid_visitno"]:
        warnings.append("%d visit identifier(s) have an unusable VisitNo and were excluded as unscorable." % an.counts["visits_invalid_visitno"])
    ambiguous = an.counts["visits_excluded_partial_timestamps"] + an.counts["visits_excluded_invalid_vitaltime"]
    if ambiguous:
        warnings.append("%d visit(s) had ambiguous timestamps and were excluded instead of being scored from convenient rows." % ambiguous)
    if cutoff is None and p.stats.get("latest_vital"):
        warnings.append("Source data end at %s. If %s is a partial month, set a reporting cutoff to confirm the period." % (p.stats["latest_vital"], mlabel))
    if an.set_status != "calculated":
        warnings.append("Main five-parameter compliance is Not Verifiable: %s. Historical monitoring is complete." % (p.sets_reason or "mandatory parameter source missing"))
    meta = ReportMeta(calendar.month_name[month], year, os.path.basename(input_path), datetime.now(), used, unused, notes, schema_notes=schema_notes,
                      warnings=warnings, row_limit=row_limit, date_system=p.ins.date_system, cancel_check=cancelled, policy_notes=policy_notes,
                      set_unavailable_reason=p.sets_reason, file_sha256=p.sha)
    prog("Generate management workbook", 0.0)
    t = time.time()
    tmp = tempfile.mkdtemp(prefix="clvcr_out_", dir=work_dir)
    try:
        staged = os.path.join(tmp, "private_output.xlsx")
        try:
            sheets = write_management_workbook(staged, an, meta, tmpdir=tmp)
        except _Cancelled:
            raise Cancelled()
        timings["excel_write_seconds"] = round(time.time() - t, 1)
        prog("Verify calculations and workbook", None)
        t = time.time()
        ver = verify_output(staged, an, sheets, row_limit=row_limit)
        timings["verify_seconds"] = round(time.time() - t, 1)
        if not all(ok for _n, ok, _d in ver):
            bad = [n for n, ok, _d in ver if not ok]
            _audit(registry, "generation_failed", p, year, month, policies, "failed", {"reason": "verification", "failed_checks": bad})
            return GenerationResult("failed", "Report verification failed (%s); no output was published." % "; ".join(bad), analysis=an, verification=ver,
                                    reconcile=p.rec, timings=timings)
        if cancelled():
            raise Cancelled()
        prog("Publish completed report", None)
        try:
            publish_atomic(staged, output_path)
        except PermissionError:
            return GenerationResult("failed", LOCKED_MESSAGE, analysis=an, verification=ver, reconcile=p.rec, timings=timings)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    timings["total_seconds"] = round(time.time() - t_all, 1)
    status = "completed" if an.set_status == "calculated" else "partial"
    msg = ("Management workbook generated and verified (main compliance + five-parameter sets + patient detail + repeat-visit review)." if status == "completed" else
           "Historical monitoring and patient detail were generated and verified. The MAIN five-parameter compliance is Not Verifiable because a "
           "mandatory parameter has no source column in this file.")
    _audit(registry, "generation_completed", p, year, month, policies, status, {"eligible_visits": an.total_visits, "compliant": an.total_compliant,
                                                                            "exclusions": {k: v for k, v in an.counts.items() if k.startswith("visits_excluded") or k.startswith("visits_priority3") or k == "visits_outside_reporting_period"},
                                                                            "mappings": schema_notes, "sheets_used": used, "duplicates": p.rec.dup_rows_per_sheet,
                                                                            "validation": [[n, ok] for n, ok, _d in ver], "report_sheets": sheets})
    return GenerationResult(status, msg, output_path, an, [], warnings + meta.overflow_notes, ver, p.rec, timings, {"all": ", ".join(sheets)},
                            [_issue_dict(i) for i in p.issues])


def _audit(registry, event: str, p: Prepared, year: int, month: int, policies: dict, status: str, extra: dict) -> None:
    if registry is None:
        return
    try:
        registry.audit(event, {"file_sha256": p.sha, "year": year, "month": month, "worksheets": sorted(p.names.values()), "policies": policies,
                               "status": status, "engine": ENGINE_VERSION, "config": CONFIG_VERSION, **extra})
    except OSError:
        pass


def generate(input_path: str, output_path: str, year: int, month: int, work_dir: Optional[str] = None, cutoff: Optional[datetime] = None,
             cfg: ReportConfig = DEFAULT_CONFIG, progress: Progress = None, should_cancel: Optional[Callable[[], bool]] = None,
             row_limit: int = EXCEL_MAX_ROWS, approvals_fn: ApprovalsFn = None, overrides: Optional[Dict[str, str]] = None,
             policies: Optional[Dict[str, bool]] = None, stage_db_path: Optional[str] = None, registry=None,
             ignore: Optional[List[str]] = None) -> GenerationResult:
    """Single-month convenience wrapper: prepare + generate_month. Nothing is left at the destination on failure/cancel."""
    if os.path.abspath(input_path) == os.path.abspath(output_path):
        return GenerationResult("failed", "The output file must be different from the input file; the original is never overwritten.")
    if work_dir:
        os.makedirs(work_dir, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="clvcr_", dir=work_dir)
    p = None
    try:
        try:
            p = prepare(input_path, stage_db_path or os.path.join(tmp, "staging.sqlite"), approvals_fn, overrides, policies, year, month, progress, should_cancel, ignore)
        except _Invalid as exc:
            return GenerationResult("failed", exc.ins.errors[0], errors=exc.ins.errors, warnings=exc.ins.warnings)
        return generate_month(p, input_path, output_path, year, month, tmp, cutoff, cfg, progress, should_cancel, row_limit, policies, registry)
    except (Cancelled, InterruptedError):
        return GenerationResult("cancelled", "Report generation was cancelled. No output was produced.")
    except WorkbookError as exc:
        return GenerationResult("failed", str(exc))
    except PermissionError:
        return GenerationResult("failed", LOCKED_MESSAGE)
    except MemoryError:
        return GenerationResult("failed", "The computer ran out of memory while processing this workbook. Close other programs and try again.")
    finally:
        if p is not None:
            p.db.close()
        shutil.rmtree(tmp, ignore_errors=True)
        _rm(output_path + ".partial")


def _rm(p):
    try:
        os.remove(p)
    except OSError:
        pass


def _dt_ms(dt: datetime) -> int:
    from app.calculations.timeutil import datetime_to_ms
    return datetime_to_ms(dt)
