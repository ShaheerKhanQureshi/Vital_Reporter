"""Data Validation Assistant: preflight statistics and grouped, actionable issues.

Everything is computed from the staged table (a COMPLETE scan, never a sample) and reported as aggregates - no patient
identifiers. Issues are grouped by category and counted, never listed row by row.

Issue classes
  auto    A  resolved automatically and safely (formatting variants, P1 == 1, verified alias, approved profile mapping)
  review  B  needs an authorised user decision (unknown header, unverified VISIT_DATE, conflicting site columns, unknown Priority)
  block   C  blocks the affected calculation until fixed (missing mandatory field, mass rejection, failed reconciliation)
"""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from app.calculations.timeutil import DAYS_1904_OFFSET, EPOCH_1904, ms_to_datetime
from app.calculations.windows import select_parameter
from app.config import MANDATORY_COLUMNS, READING_COLUMNS
from app.utils.ids import is_invalid_ward, parse_priority, priority_format, priority_token

HIGH_REJECT_RATE = 0.05          # more than 5% of visits unresolved => escalate from "review" to "block"
POLICY_UNKNOWN_PRIORITY = "exclude_unknown_priority"
POLICY_SITE_CONFLICT = "exclude_site_conflicts"

AUTO, REVIEW, BLOCK = "auto", "review", "block"


@dataclass
class Issue:
    id: str
    category: str                    # auto | review | block
    kind: str
    title: str
    detail: str = ""                 # source value or header (never patient data)
    suggestion: str = ""
    why: str = ""
    rows: int = 0
    visits: int = 0
    months: List[str] = field(default_factory=list)
    sheets: List[str] = field(default_factory=list)
    actions: List[str] = field(default_factory=list)
    requires_approval: bool = False
    denominator_impact: Optional[int] = None      # visits that would leave the denominator if left unresolved
    candidates: List[str] = field(default_factory=list)
    resolved: bool = False
    resolution: str = ""
    payload: dict = field(default_factory=dict)   # machine data the GUI sends back (header, canonical, ...)

    @property
    def open_blocking(self) -> bool:
        return self.category in (REVIEW, BLOCK) and not self.resolved and self.kind not in ("unknown_header", "extra_info")


def _month_of_serial(day_serial: float, date_system: str) -> Optional[Tuple[int, int]]:
    try:
        d = day_serial + (DAYS_1904_OFFSET if date_system == EPOCH_1904 else 0)
        if d < 61:
            return None
        dt = ms_to_datetime(int(d * 86_400_000))
        return dt.year, dt.month
    except (OverflowError, ValueError):
        return None


def _mlabel(ym: Tuple[int, int]) -> str:
    import calendar
    return "%s %d" % (calendar.month_name[ym[1]], ym[0])


def scan_staged(db: sqlite3.Connection, date_system: str, sheet_names: Dict[int, str]) -> dict:
    """Complete-scan statistics over the staged ``raw`` table (dup rows excluded). Aggregates only."""
    st: dict = {"scan": "complete", "rows": {}, "months": {}, "priority": {}, "ward": {}, "timestamps": {}, "site_conflict": {}}
    for idx, n, nv in db.execute("SELECT sheet_idx, COUNT(*), COUNT(DISTINCT kmr||char(31)||kvn) FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY sheet_idx"):
        st["rows"][idx] = {"rows": n, "visits": nv}
    st["rows_total"] = db.execute("SELECT COUNT(*) FROM raw").fetchone()[0]
    st["rows_invalid_identifier"] = db.execute("SELECT COUNT(*) FROM raw WHERE idflag IN (1,2)").fetchone()[0]

    # ---- reporting months by visit (first valid admission), exact
    months: Counter = Counter()
    latest = None
    for (mn, mx) in db.execute("SELECT MIN(CAST(AdmissionTime AS REAL)), MAX(CAST(VitalTime AS REAL)) FROM raw WHERE dup=0 AND idflag IN (0,4) "
                               "AND typeof(AdmissionTime) IN ('integer','real') GROUP BY kmr, kvn"):
        ym = _month_of_serial(mn, date_system)
        if ym:
            months[ym] += 1
        if mx is not None:
            latest = mx if latest is None else max(latest, mx)
    st["months"] = {"%04d-%02d" % ym: {"label": _mlabel(ym), "visits": n} for ym, n in sorted(months.items())}
    st["latest_vital_serial"] = latest
    if latest is not None:
        ym = _month_of_serial(latest, date_system)
        try:
            d = latest + (DAYS_1904_OFFSET if date_system == EPOCH_1904 else 0)
            st["latest_vital"] = ms_to_datetime(int(d * 86_400_000)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            st["latest_vital"] = None

    # ---- priority formats by worksheet and by admission month (rows / distinct visits), exact
    pri: Dict[str, dict] = {}
    q = ("SELECT sheet_idx, Priority, typeof(Priority), CAST(AdmissionTime AS INTEGER), COUNT(*), COUNT(DISTINCT kmr||char(31)||kvn) "
         "FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY sheet_idx, Priority, typeof(Priority), CAST(AdmissionTime AS INTEGER)")
    by_token: Dict[str, dict] = {}
    for idx, val, _t, day, n, nv in db.execute(q):
        norm = parse_priority(val)
        key = "P%d" % norm if norm else "unknown"
        ym = _month_of_serial(float(day), date_system) if day else None
        ml = _mlabel(ym) if ym else "no valid admission"
        sh = sheet_names.get(idx, str(idx))
        for scope in ("ALL", sh, ml):
            d = pri.setdefault(scope, Counter())
            d[key + "_rows"] += n
            d[key + "_visit_days"] += nv          # distinct visits per admission day; exact visit totals come from by_token
        tok = priority_token(val)
        b = by_token.setdefault(tok, {"token": tok, "format": priority_format(val), "normalized": norm, "rows": 0, "sheets": set(), "months": set()})
        b["rows"] += n
        b["sheets"].add(sh)
        b["months"].add(ml)
    st["priority"] = {k: dict(v) for k, v in pri.items()}
    st["priority_tokens"] = sorted(({**v, "sheets": sorted(v["sheets"]), "months": sorted(v["months"])} for v in by_token.values()),
                                   key=lambda x: -x["rows"])
    # exact distinct VISIT counts per Priority outcome (a visit with several priorities counts once per outcome)
    vis: Counter = Counter()
    for val, nv in db.execute("SELECT Priority, COUNT(DISTINCT kmr||char(31)||kvn) FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY Priority"):
        p = parse_priority(val)
        vis["P%d" % p if p else "unknown"] += nv
    st["priority_visits"] = dict(vis)
    # visits that have ONLY unknown-priority rows vs. those mixed (exact)
    st["visits_unknown_priority"] = _count_unknown_priority_visits(db)

    # ---- ward formats
    wc: Counter = Counter()
    for w, n in db.execute("SELECT Ward_Category, COUNT(*) FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY Ward_Category"):
        wc["invalid" if is_invalid_ward(w) else ("non-critical (observation)" if "observation" in str(w).lower() else "critical")] += n
    st["ward"] = dict(wc)

    # ---- timestamps
    ts = {}
    for col in ("AdmissionTime", "DISCHARGE_DATE", "VitalTime"):
        r = db.execute("SELECT SUM(typeof(%s) IN ('integer','real')), SUM(%s IS NULL), COUNT(*) FROM raw WHERE dup=0 AND idflag IN (0,4)" % (col, col)).fetchone()
        ts[col] = {"valid_numeric": r[0] or 0, "blank": r[1] or 0, "other": (r[2] or 0) - (r[0] or 0) - (r[1] or 0), "rows": r[2] or 0}
    st["timestamps"] = ts
    r = db.execute("SELECT SUM(CAST(AdmissionTime AS REAL) <= CAST(DISCHARGE_DATE AS REAL)), COUNT(*), MIN(CAST(AdmissionTime AS REAL)), MAX(CAST(AdmissionTime AS REAL)) "
                   "FROM raw WHERE dup=0 AND idflag IN (0,4) AND typeof(AdmissionTime) IN ('integer','real') AND typeof(DISCHARGE_DATE) IN ('integer','real')").fetchone()
    st["admission_sample"] = {"rows_checked": r[1] or 0, "admission_not_after_discharge": r[0] or 0}
    st["visits_missing_admission"] = db.execute(
        "SELECT COUNT(*) FROM (SELECT 1 FROM raw WHERE dup=0 AND idflag IN (0,4) GROUP BY kmr, kvn "
        "HAVING SUM(typeof(AdmissionTime) IN ('integer','real'))=0)").fetchone()[0]

    # ---- ER vs secondary site column
    try:
        r = db.execute("SELECT COUNT(*), COUNT(DISTINCT r.kmr||char(31)||r.kvn) FROM raw r JOIN raw_extra x ON x.sheet_idx=r.sheet_idx AND x.rownum=r.rownum "
                       "WHERE r.dup=0 AND r.idflag IN (0,4) AND x.SiteAlt IS NOT NULL AND lower(trim(CAST(r.ER AS TEXT))) <> lower(trim(CAST(x.SiteAlt AS TEXT)))").fetchone()
        st["site_conflict"] = {"rows": r[0], "visits": r[1]}
    except sqlite3.Error:
        st["site_conflict"] = {"rows": 0, "visits": 0}
    st["parameter_sources"] = parameter_source_stats(db)
    return st


def parameter_source_stats(db: sqlite3.Connection) -> dict:
    """Machine-first source selection counts over the WHOLE staged file (aggregate only; no per-row prompts)."""
    per = {p: {"machine": 0, "primary": 0, "missing": 0, "disagree": 0} for p in READING_COLUMNS}
    cols = ", ".join("x.%s, x.%s_M" % (p, p) for p in READING_COLUMNS)
    try:
        cur = db.execute("SELECT %s FROM raw r JOIN raw_extra x ON x.sheet_idx=r.sheet_idx AND x.rownum=r.rownum WHERE r.dup=0 AND r.idflag IN (0,4)" % cols)
        for row in cur:
            for i, p in enumerate(READING_COLUMNS):
                s = select_parameter(p, row[2 * i], row[2 * i + 1])
                d = per[p]
                d["machine" if s.source == "Machine" else "primary" if s.source == "Primary fallback" else "missing"] += 1
                d["disagree"] += s.disagree
    except sqlite3.Error:
        pass
    tot = {k: sum(per[p][k] for p in per) for k in ("machine", "primary", "missing", "disagree")}
    return {"by_parameter": per, "total": tot}


def _count_unknown_priority_visits(db: sqlite3.Connection) -> int:
    """Exact number of distinct visits having at least one row whose Priority is not recognised."""
    bad = set()
    for kmr, kvn, pri in db.execute("SELECT kmr, kvn, Priority FROM raw WHERE dup=0 AND idflag IN (0,4)"):
        if parse_priority(pri) is None:
            bad.add((kmr, kvn))
    return len(bad)


def build_issues(schemas, st: dict, sheet_names: Dict[int, str], policies: Dict[str, bool], rec=None,
                 ward_policy_note: bool = True) -> List[Issue]:
    issues: List[Issue] = []
    total_visits = sum(v["visits"] for v in st["rows"].values()) or 0

    for sc in schemas:
        mp = sc.mapping
        name = sc.sheet.name
        if mp is None:
            continue
        for m in mp.matches:
            if m.level == "A" and m.header != m.canonical and m.canonical:
                issues.append(Issue("auto-%s-%s" % (name, m.header), AUTO, "format_variant", "Header formatting variant recognised",
                                    '"%s" -> %s' % (m.header, m.canonical), "Mapped automatically (case/spacing/underscore only).",
                                    sheets=[name], resolved=True, resolution="Automatic"))
            elif m.level == "B":
                issues.append(Issue("alias-%s-%s" % (name, m.header), AUTO, "approved_alias", "Approved alias applied",
                                    '"%s" -> %s' % (m.header, m.canonical), m.note, sheets=[name], resolved=True, resolution="Approved alias registry"))
        for c, lvl in mp.applied_levels.items():
            if lvl.startswith("C") or lvl.startswith("D"):
                issues.append(Issue("prof-%s-%s" % (name, c), AUTO, "approved_profile_mapping", "Previously approved mapping reused",
                                    '"%s" -> %s' % (mp.used_headers.get(c, "?"), c), "Applied because this exact source layout was approved earlier.",
                                    sheets=[name], resolved=True, resolution="Approved source profile"))
        for m in mp.pending_conditional:
            req = m.canonical in MANDATORY_COLUMNS
            adm = st.get("admission_sample", {})
            issues.append(Issue(
                "cond-%s-%s" % (name, m.header), REVIEW, "conditional_mapping", "Conditional mapping needs approval",
                '"%s" -> %s?' % (m.header, m.canonical), "Confirm only if this export's %s really is the %s." % (m.header, m.canonical),
                why=m.note + " Confirming a column name cannot repair missing, inaccurate or contradictory timestamps; the data are still validated.",
                rows=sc.data_rows, sheets=[name], actions=["Accept verified mapping", "Select different source column", "Keep unresolved", "Cancel generation"],
                requires_approval=True, denominator_impact=total_visits if req else None,
                payload={"canonical": m.canonical, "header": m.header, "profile": sc.profile, "sheet": name}))
        for col in mp.missing_required:
            cands = [m.header for m in mp.unknown] + [m.header for m in mp.pending_conditional]
            issues.append(Issue("miss-%s-%s" % (name, col), BLOCK, "missing_required_field", "Mandatory field not found",
                                col, "Select the source column that holds %s, or change the file." % col,
                                why="Monitoring compliance cannot be calculated without %s." % col, sheets=[name],
                                rows=sc.data_rows, actions=["Select different source column", "Change file", "Cancel generation"],
                                candidates=cands, denominator_impact=total_visits, payload={"canonical": col, "profile": sc.profile, "sheet": name}))
        for cl in mp.collisions:
            if cl.kind.startswith("resolved_"):
                issues.append(Issue("coll-%s-%s" % (name, cl.canonical), AUTO, "collision_resolved", "Header collision resolved by reviewer",
                                    ", ".join(cl.headers), cl.note, sheets=[name], resolved=True, resolution="Reviewer selection"))
            elif cl.kind == "dual_semantic":
                sc_ = st.get("site_conflict", {})
                bad = sc_.get("visits", 0)
                if bad:
                    ok_policy = policies.get(POLICY_SITE_CONFLICT, False)
                    issues.append(Issue("site-conflict-%s" % name, REVIEW, "site_column_conflict", "ER and loc_code disagree",
                                        " vs ".join(cl.headers), "Verify the site columns at the source, or select the authoritative column.",
                                        why="Site decides which facility a visit is scored for. Conflicting values cannot be assigned silently.",
                                        rows=sc_.get("rows", 0), visits=bad, sheets=[name],
                                        actions=["Select different source column", "Exclude under an explicitly approved policy", "Cancel generation"],
                                        requires_approval=True, denominator_impact=bad, resolved=ok_policy,
                                        resolution="Excluded under approved policy" if ok_policy else "",
                                        payload={"canonical": cl.canonical, "headers": cl.headers, "policy": POLICY_SITE_CONFLICT}))
                else:
                    issues.append(Issue("site-both-%s" % name, AUTO, "dual_site_columns_agree", "ER and loc_code both present - values agree",
                                        " + ".join(cl.headers), "ER is used; loc_code is identical on every row.", sheets=[name], resolved=True,
                                        resolution="Compared: no conflict"))
            else:
                issues.append(Issue("coll-%s-%s" % (name, cl.canonical), REVIEW, "header_collision", "Two source headers map to the same field",
                                    ", ".join(cl.headers), "Choose which source column to use for %s." % cl.canonical,
                                    why="Neither column is discarded silently. If their values differ materially the scope stays blocked.",
                                    sheets=[name], actions=["Select different source column", "Change file", "Cancel generation"],
                                    candidates=cl.headers, requires_approval=True, denominator_impact=total_visits,
                                    payload={"canonical": cl.canonical, "headers": cl.headers, "profile": sc.profile, "sheet": name}))
        for m in mp.unknown:
            issues.append(Issue("unk-%s-%s" % (name, m.header), REVIEW, "unknown_header", "Unrecognised column",
                                m.header, 'Column "%s" could not be automatically matched. Review its meaning.' % m.header,
                                why="Unknown columns are ignored unless an authorised reviewer maps them. No fuzzy matching is applied.",
                                sheets=[name], actions=["Review mapping", "Keep unresolved"], candidates=m.suggestions,
                                payload={"header": m.header, "profile": sc.profile, "sheet": name}))
        for m in mp.ignored:
            issues.append(Issue("ign-%s-%s" % (name, m.header), AUTO, "ignored_column", "Column ignored in calculations", m.header, m.note,
                                sheets=[name], resolved=True, resolution="Ignored (source unchanged)"))
        for m in mp.alternates:
            issues.append(Issue("alt-%s-%s" % (name, m.header), AUTO, "alternate_candidate", "Alternate column not used", m.header,
                                '"%s" could also be %s, but %s is already mapped from another column.' % (m.header, m.canonical, m.canonical),
                                sheets=[name], resolved=True, resolution="Existing mapping kept"))
        for h in mp.ignore_refused:
            issues.append(Issue("ignref-%s-%s" % (name, h), AUTO, "ignore_refused", "A mandatory field cannot be ignored", h,
                                "This column feeds a mandatory field or a mandatory vital parameter and cannot be ignored.", sheets=[name],
                                resolved=True, resolution="Ignore request refused"))
        if not sc.readings_available:
            have = [c for c in READING_COLUMNS if c in sc.columns]
            issues.append(Issue("sets-%s" % name, AUTO, "extra_info", "Five-reading fields not all present",
                                ", ".join(sc.readings_missing), "Historical monitoring is available. Main five-parameter compliance cannot be "
                                "verified because a mandatory parameter has no primary or machine source column.", sheets=[name], resolved=True,
                                resolution="Set metrics marked Not Available (never zero)"))

    # ---- different source layouts inside one workbook are never combined silently
    profiles = {sc.profile for sc in schemas}
    if len(profiles) > 1:
        ok_p = policies.get("allow_mixed_layouts", False)
        issues.append(Issue("mixed-layouts", REVIEW, "mixed_source_layouts", "Worksheets have different source layouts",
                            ", ".join(sc.sheet.name for sc in schemas), "Confirm that these worksheets belong to the same export and period before combining them.",
                            why="Data from different exports must never be joined automatically on MRNo + VisitNo alone. Duplicate/overlap checking is still performed.",
                            sheets=[sc.sheet.name for sc in schemas], actions=["Approve combining these worksheets", "Change file", "Cancel generation"],
                            requires_approval=True, resolved=ok_p, resolution="Combination approved by reviewer" if ok_p else "",
                            payload={"policy": "allow_mixed_layouts"}))

    # ---- Priority
    unk_visits = st.get("visits_unknown_priority", 0)
    toks = [t for t in st.get("priority_tokens", []) if t["normalized"] is None]
    if toks:
        rate = unk_visits / total_visits if total_visits else 1.0
        ok_policy = policies.get(POLICY_UNKNOWN_PRIORITY, False) and rate <= HIGH_REJECT_RATE
        cat = BLOCK if rate > HIGH_REJECT_RATE else REVIEW
        shown = ", ".join("%s (%d rows)" % (t["token"], t["rows"]) for t in toks[:6])
        issues.append(Issue(
            "priority-unknown", cat, "unknown_priority", "Unrecognised Priority values",
            shown + (" ..." if len(toks) > 6 else ""),
            "These values require review before affected visits can be scored." + (
                " The unknown rate (%.1f%% of visits) is unexpectedly high: check the file/mapping instead of excluding." % (100 * rate) if rate > HIGH_REJECT_RATE else ""),
            why="A missing or unknown Priority is never treated as Priority 1 or 2. Excluding thousands of visits silently could hide real patients.",
            rows=sum(t["rows"] for t in toks), visits=unk_visits,
            months=sorted({m for t in toks for m in t["months"]}), sheets=sorted({s for t in toks for s in t["sheets"]}),
            actions=(["Exclude under an explicitly approved policy"] if cat == REVIEW else []) + ["Change file", "Revalidate", "Cancel generation"],
            requires_approval=True, denominator_impact=unk_visits, resolved=ok_policy,
            resolution="Excluded under approved policy" if ok_policy else "", payload={"policy": POLICY_UNKNOWN_PRIORITY}))
    recognised = [t for t in st.get("priority_tokens", []) if t["normalized"] is not None]
    fmts = sorted({t["format"] for t in recognised})
    if recognised:
        issues.append(Issue("priority-formats", AUTO, "priority_formats", "Priority formats recognised automatically",
                            "; ".join(fmts), "P1/P2/P3, numeric and text numbers are normalised; the original value is kept for traceability.",
                            rows=sum(t["rows"] for t in recognised), resolved=True, resolution="Automatic"))

    # ---- admission / timestamps
    vma = st.get("visits_missing_admission", 0)
    if vma:
        rate = vma / total_visits if total_visits else 1
        issues.append(Issue("adm-missing", BLOCK if rate > HIGH_REJECT_RATE else REVIEW, "missing_admission",
                            "Visits without a valid admission timestamp", "AdmissionTime", "Verify the admission column or the source export.",
                            why="Admission time defines the reporting month and LOS. Affected visits are excluded and counted (documented baseline policy), never guessed.",
                            visits=vma, denominator_impact=vma, resolved=rate <= HIGH_REJECT_RATE, resolution="Excluded and counted (baseline policy)" if rate <= HIGH_REJECT_RATE else "",
                            actions=["Review affected records securely", "Change file", "Cancel generation"]))
    wd = st.get("ward", {})
    if wd.get("invalid"):
        issues.append(Issue("ward-invalid", AUTO, "ward_invalid", "Invalid Ward_Category rows (NULL / 0 / blank)", "Ward_Category",
                            "Visits with an invalid ward are excluded under the documented baseline policy and counted in the report.",
                            rows=wd["invalid"], resolved=True, resolution="Documented baseline policy"))
    return issues


def readiness(issues: Sequence[Issue]) -> str:
    if any(i.category == BLOCK and not i.resolved for i in issues):
        return "No"
    if any(i.open_blocking for i in issues):
        return "Needs Review"
    return "Yes"


def diagnose_zero_eligible(counts: Counter, month_label: str, months_found: Dict[str, dict]) -> List[str]:
    """Plain-language explanation for an empty result. Used instead of a green reconciliation."""
    c = counts
    out = []
    scanned = c["visits_scanned"]
    out.append("%d visit(s) were scanned but none was eligible for %s." % (scanned, month_label))
    reasons = [("visits_outside_reporting_period", "admitted outside the selected month (reporting month mismatch)"),
               ("visits_priority3_excluded", "Priority 3 (excluded by policy)"),
               ("visits_excluded_unknown_priority", "an unrecognised Priority value (check Priority parsing / formats)"),
               ("visits_excluded_invalid_ward", "an invalid Ward_Category"),
               ("visits_excluded_invalid_site", "a missing site (ER)"),
               ("visits_excluded_site_column_conflict", "conflicting ER / loc_code site columns"),
               ("visits_excluded_invalid_admission", "a missing or invalid admission timestamp (check the admission mapping)"),
               ("visits_excluded_missing_discharge", "no discharge timestamp"),
               ("visits_excluded_invalid_discharge", "an invalid discharge timestamp"),
               ("visits_excluded_negative_los", "a discharge earlier than admission"),
               ("visits_excluded_conflicting_metadata", "conflicting metadata across its rows"),
               ("visits_excluded_partial_timestamps", "partly missing timestamps"),
               ("visits_excluded_invalid_vitaltime", "an unreadable vital timestamp"),
               ("visits_invalid_visitno", "an unusable VisitNo")]
    for k, label in sorted(reasons, key=lambda x: -c[x[0]]):
        if c[k]:
            out.append("%d visit(s): %s." % (c[k], label))
    if months_found:
        out.append("Admission months present in the file: %s." % ", ".join("%s (%d visits)" % (v["label"], v["visits"]) for v in months_found.values()))
    return out
