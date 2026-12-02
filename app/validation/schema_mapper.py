"""Centralised, deterministic source-column recognition.

Levels
------
A  Safe formatting match      case / spaces / underscores / hyphens only            -> automatic when unambiguous
B  Approved semantic alias    controlled, versioned registry (``loc_code`` -> ER)   -> automatic, reported as an alias
C  Conditional mapping        plausible but clinically different (``VISIT_DATE`` -> AdmissionTime)
                                                                                    -> NEVER automatic; needs an approved
                                                                                       source profile or an authorised approval
D  Unknown                    nothing matched                                       -> listed with candidates for review; no
                                                                                       fuzzy auto-mapping, ever

Nothing here reads patient data. The module is pure (no I/O); persistence lives in ``registry.py``.
"""
from __future__ import annotations

import difflib
import hashlib
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from app.config import IGNORED_KNOWN_NORMALIZED, MACHINE_COLUMNS, MANDATORY_COLUMNS, READING_COLUMNS, SOURCE_COLUMNS

ALIAS_REGISTRY_VERSION = "2"

CANONICAL_FIELDS: Tuple[str, ...] = tuple(SOURCE_COLUMNS) + tuple(READING_COLUMNS) + tuple(MACHINE_COLUMNS)

# Level B: approved semantic aliases, keyed by the NORMALISED header. Changing this table is a code change + version bump.
APPROVED_ALIASES: Dict[str, Tuple[str, str]] = {
    "loccode": ("ER", "loc_code is the location / site code and represents the same business field as ER (site)."),
    "vitaldatetime": ("VitalTime", "Vital Date Time is the timestamp of the vital record (same field as VitalTime)."),
    "wardname": ("Ward_Category", "Ward Name carries the ward used for the established ward-based Critical / Non-Critical classification."),
}

# Level C: plausible, but meaning can differ. Never mapped without an approved source profile.
CONDITIONAL_MAPPINGS: Dict[str, Tuple[str, str]] = {
    "visitdate": ("AdmissionTime",
                  "VISIT_DATE may be the registration/visit date rather than the clinical admission timestamp. "
                  "Admission time drives the reporting month, LOS and every expected-vital count, so the meaning must be "
                  "confirmed for this source system before it is used."),
    "sitename": ("ER", "Site Name may be the same site identifier as ER, but this must be confirmed for the source profile before sites are scored."),
    "triage": ("Priority", "Triage may be the same priority (P1/P2/P3) as Priority, but this must be confirmed for the source profile before visits are excluded or scored."),
}

# Fields that are optional for monitoring (the report shows blank / Not Available when absent)
OPTIONAL_FIELDS = tuple(c for c in CANONICAL_FIELDS if c not in MANDATORY_COLUMNS)

LEVEL_A, LEVEL_B, LEVEL_C, LEVEL_D, LEVEL_I = "A", "B", "C", "D", "I"
PROTECTED_FROM_IGNORE = tuple(MANDATORY_COLUMNS) + tuple(READING_COLUMNS) + tuple(MACHINE_COLUMNS)


def normalize_header(h: object) -> str:
    """Lower-case alphanumerics only: 'MR_No', 'mr no', ' MRNO ' and 'MRNo' all give 'mrno'."""
    return "".join(ch for ch in str(h).lower() if ch.isalnum())


_CANON_NORM: Dict[str, str] = {normalize_header(c): c for c in CANONICAL_FIELDS}
assert len(_CANON_NORM) == len(CANONICAL_FIELDS), "canonical fields must be unique after normalisation"


@dataclass
class ColumnMatch:
    header: str
    col: int
    level: str                       # A | B | C | D
    canonical: Optional[str] = None  # None for level D
    note: str = ""
    suggestions: List[str] = field(default_factory=list)      # level C/D candidates (never applied automatically)


@dataclass
class Collision:
    canonical: str
    headers: List[str]
    cols: List[int]
    kind: str                        # "duplicate_format" | "dual_semantic" | "dual_exact"
    note: str = ""


@dataclass
class MappingResult:
    matches: List[ColumnMatch] = field(default_factory=list)
    collisions: List[Collision] = field(default_factory=list)
    columns: Dict[str, int] = field(default_factory=dict)          # canonical -> 1-based column index actually used
    used_headers: Dict[str, str] = field(default_factory=dict)     # canonical -> exact source header used
    secondary: Dict[str, Tuple[str, int]] = field(default_factory=dict)   # canonical -> (header, col) of a 2nd column to compare
    pending_conditional: List[ColumnMatch] = field(default_factory=list)  # level C awaiting approval
    unknown: List[ColumnMatch] = field(default_factory=list)              # level D
    missing_required: List[str] = field(default_factory=list)
    missing_optional: List[str] = field(default_factory=list)
    applied_levels: Dict[str, str] = field(default_factory=dict)          # canonical -> A|B|C(approved)|override
    ignored: List[ColumnMatch] = field(default_factory=list)             # known non-mandatory fields (e.g. BloodSugar) and reviewer-ignored optional columns
    alternates: List[ColumnMatch] = field(default_factory=list)          # level-C candidates for a field that is already mapped (informational)
    ignore_refused: List[str] = field(default_factory=list)              # headers a user tried to ignore that are protected
    recognised_hits: int = 0
    signature: str = ""

    @property
    def blocking(self) -> bool:
        return bool(self.missing_required or self.collisions_blocking or self.pending_conditional_required)

    @property
    def collisions_blocking(self) -> List[Collision]:
        return [c for c in self.collisions if c.kind in ("duplicate_format", "dual_exact")]

    @property
    def pending_conditional_required(self) -> List[ColumnMatch]:
        return [m for m in self.pending_conditional if m.canonical in MANDATORY_COLUMNS]


def source_profile_signature(headers: Iterable[str]) -> str:
    """Identifier of a source layout: hash of the sorted set of normalised headers. Contains no patient data."""
    norm = sorted({normalize_header(h) for h in headers if normalize_header(h)})
    return hashlib.sha256("|".join(norm).encode("utf-8")).hexdigest()[:16]


def suggest_fields(header: str, taken: Iterable[str] = (), n: int = 4) -> List[str]:
    """Candidate canonical fields for an unknown header, for HUMAN review only (never applied)."""
    taken = set(taken)
    pool = [c for c in CANONICAL_FIELDS if c not in taken]
    key = normalize_header(header)
    scored = sorted(pool, key=lambda c: -difflib.SequenceMatcher(None, key, normalize_header(c)).ratio())
    best = [c for c in scored if difflib.SequenceMatcher(None, key, normalize_header(c)).ratio() >= 0.5][:n]
    return best or scored[:n]


def classify_header(header: str) -> Tuple[str, Optional[str], str]:
    """Return (level, canonical_or_None, note) for one header, ignoring other columns."""
    key = normalize_header(header)
    if key in IGNORED_KNOWN_NORMALIZED:
        return LEVEL_I, None, "Known glucose field: not one of the five mandatory parameters; ignored in calculations (source data unchanged)."
    if key in _CANON_NORM:
        canon = _CANON_NORM[key]
        note = "" if header == canon else "Formatting variant of %s." % canon
        return LEVEL_A, canon, note
    if key in APPROVED_ALIASES:
        canon, why = APPROVED_ALIASES[key]
        return LEVEL_B, canon, why
    if key in CONDITIONAL_MAPPINGS:
        canon, why = CONDITIONAL_MAPPINGS[key]
        return LEVEL_C, canon, why
    return LEVEL_D, None, ""


def map_headers(headers: Dict[int, str], approvals: Optional[Dict[str, str]] = None,
                overrides: Optional[Dict[str, str]] = None, rejected: Iterable[Tuple[str, str]] = (),
                ignore: Iterable[str] = ()) -> MappingResult:
    """Map one worksheet's headers (column index -> header text).

    ``approvals``  canonical -> exact source header, already approved for THIS source profile (registry lookup done by caller).
    ``overrides``  canonical -> exact source header chosen by the reviewer for this run (collision / unknown-column resolution).
                   An override on a level-C or level-D header is only honoured when it is also in ``approvals`` (approval record)
                   - the caller passes both after the reviewer confirmed. Overrides on collisions simply pick one column.
    ``rejected``   (canonical, header) pairs that were revoked or rejected: never applied.
    """
    approvals = approvals or {}
    overrides = overrides or {}
    rejected_set = {(c, normalize_header(h)) for c, h in rejected}
    res = MappingResult(signature=source_profile_signature(headers.values()))
    by_canon: Dict[str, List[ColumnMatch]] = {}
    ignore_set = set(ignore)
    for ci in sorted(headers):
        h = headers[ci]
        level, canon, note = classify_header(h)
        m = ColumnMatch(h, ci, level, canon, note)
        res.matches.append(m)
        if level == LEVEL_I:
            res.ignored.append(m)
            continue
        if h in ignore_set:
            if canon in PROTECTED_FROM_IGNORE:
                res.ignore_refused.append(h)          # a mandatory / five-parameter source can never be ignored
            else:
                m.note = "Ignored by reviewer for this run (source unchanged)."
                res.ignored.append(m)
                continue
        if canon and (canon, normalize_header(h)) in rejected_set:
            m.level, m.note = LEVEL_D, "This mapping was rejected / revoked and is not applied."
            m.suggestions = suggest_fields(h)
            m.canonical = None
            res.unknown.append(m)
            continue
        if level in (LEVEL_A, LEVEL_B):
            res.recognised_hits += 1
            by_canon.setdefault(canon, []).append(m)
        elif level == LEVEL_C:
            if approvals.get(canon) == h:
                res.recognised_hits += 1
                m.note = "Approved for this source profile. " + note
                by_canon.setdefault(canon, []).append(m)
                res.applied_levels[canon] = "C (approved)"
            else:
                m.suggestions = [canon]
                res.pending_conditional.append(m)
        else:
            m.suggestions = suggest_fields(h)
            if any(approvals.get(c) == h for c in CANONICAL_FIELDS):
                canon2 = next(c for c in CANONICAL_FIELDS if approvals.get(c) == h)
                m.level, m.canonical = LEVEL_D, canon2
                m.note = "Approved for this source profile (reviewer-mapped)."
                res.recognised_hits += 1
                by_canon.setdefault(canon2, []).append(m)
                res.applied_levels[canon2] = "D (approved)"
            else:
                res.unknown.append(m)

    for canon, ms in by_canon.items():
        chosen: Optional[ColumnMatch] = None
        if len(ms) == 1:
            chosen = ms[0]
        else:
            kinds = {m.level for m in ms}
            exact_dupes = len({m.header for m in ms}) < len(ms)
            hdrs = [m.header for m in ms]
            override = overrides.get(canon)
            semantic = (LEVEL_B in kinds) and not exact_dupes and canon == "ER"
            kind = "dual_exact" if exact_dupes else ("dual_semantic" if semantic else "duplicate_format")
            note = ("Several source headers (%s) map to %s. None is discarded silently." % (", ".join(hdrs), canon))
            if override is not None and override in hdrs:
                chosen = next(m for m in ms if m.header == override)
                res.applied_levels[canon] = "override"
                res.collisions.append(Collision(canon, hdrs, [m.col for m in ms], "resolved_" + kind, note))
            elif kind == "dual_semantic":
                # ER + loc_code: ER is the requested output header and is used; the other column is kept for value comparison.
                chosen = next(m for m in ms if m.level == LEVEL_A)
                other = next(m for m in ms if m is not chosen)
                res.secondary[canon] = (other.header, other.col)
                res.collisions.append(Collision(canon, hdrs, [m.col for m in ms], kind,
                                                note + " Values are compared row by row; a conflict blocks the affected visits."))
            else:
                res.collisions.append(Collision(canon, hdrs, [m.col for m in ms], kind, note))
        if chosen is not None:
            res.columns[canon] = chosen.col
            res.used_headers[canon] = chosen.header
            res.applied_levels.setdefault(canon, chosen.level)

    still = []
    for m in res.pending_conditional:
        (res.alternates if m.canonical in res.columns else still).append(m)
    res.pending_conditional = still
    res.missing_required = [c for c in MANDATORY_COLUMNS if c not in res.columns]
    res.missing_optional = [c for c in OPTIONAL_FIELDS if c not in res.columns]
    return res
