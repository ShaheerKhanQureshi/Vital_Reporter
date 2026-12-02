"""Controlled reporting configuration.

These values define the clinical reporting methodology. They are deliberately NOT exposed in the
GUI; changing them requires a code change plus a new CONFIG_VERSION so that every generated report
records exactly which definitions produced it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Tuple

ENGINE_VERSION = "2.1.0"
CONFIG_VERSION = "2026.5"
METHOD_HISTORICAL = "Historical Monitoring v1 (gap-based, unchanged)"
METHOD_MAIN = "Window-Based Timely + Complete Five-Parameter Compliance W1.0"

SOURCE_COLUMNS: Tuple[str, ...] = (
    "MRNo", "VisitNo", "adm_no", "ER", "Priority", "Ward_Category", "VitalOrder", "MaxVitalOrder",
    "CheckType", "AdmissionTime", "GapMeasuredFrom", "VitalTime", "GapMinutes", "AllowedMinutes",
    "IsLastSet", "DISCHARGE_DATE", "MinsToDischarge", "LOS", "RowResult", "ComplianceCheck",
    "VITAL_COMPLIANCE_VISIT",
)
# The five measurements that make ONE complete vital set (final approved definition).
READING_COLUMNS: Tuple[str, ...] = ("HRate", "RRate", "Temp", "Saturation", "BloodPressure")
# Machine-generated (automated) counterparts: "_M". Machine-first source selection; primary values are the fallback.
MACHINE_COLUMNS: Tuple[str, ...] = tuple(c + "_M" for c in READING_COLUMNS)
# Known NON-mandatory glucose fields: recognised, never read, never counted toward the five parameters.
IGNORED_KNOWN_NORMALIZED: Tuple[str, ...] = ("bloodsugar", "bloodsugarm", "bloodglucose", "bloodglucosem", "rbs", "rbsm", "randombloodsugar", "randombloodsugarm")
# Monitoring compliance cannot run without these. adm_no is displayed when present but is not part of the visit key
# (the Aug-Oct export has no adm_no), so it is optional; VitalOrder/MaxVitalOrder/CheckType are preserved, not required.
MANDATORY_COLUMNS: Tuple[str, ...] = (
    "MRNo", "VisitNo", "ER", "Priority", "Ward_Category",
    "AdmissionTime", "VitalTime", "DISCHARGE_DATE",
)
NULL_PLACEHOLDERS = frozenset({"", "null", "none", "nan", "n/a", "na", "#n/a", "-", "nil"})


@dataclass(frozen=True)
class ReportConfig:
    critical_interval_minutes: int = 120
    non_critical_interval_minutes: int = 240
    excluded_priority: int = 3
    non_critical_keyword: str = "observation"
    site_threshold_pct: float = 50.0
    set_readings: Tuple[str, ...] = READING_COLUMNS      # one complete set = these five valid readings in one record
    visit_key: Tuple[str, str] = ("MRNo", "VisitNo")
    cohort: str = "AdmissionTime month"
    compliance_model: str = "All-or-Nothing"
    # Excel serials are doubles (~0.6 microsecond resolution). Timestamps are snapped to this
    # grid (integer milliseconds) so an exact 120:00.000 minute gap is not misread as late
    # because of binary floating-point noise. One second late is still late.
    timestamp_resolution_ms: int = 1
    # Non-numeric text VisitNo values (e.g. 'CMC' in the October source) are retained exactly as in the source
    # and scored under the key MRNo + VisitNo ("retain", default, October methodology). "exclude" is an optional,
    # documented alternative that removes such visits from scoring (they are then counted and reported).
    text_visitno_policy: str = "retain"

    def as_rows(self):
        return [
            ("Configuration version", CONFIG_VERSION),
            ("Engine version", ENGINE_VERSION),
            ("Critical monitoring interval (min)", self.critical_interval_minutes),
            ("Non-Critical monitoring interval (min)", self.non_critical_interval_minutes),
            ("Excluded Priority", self.excluded_priority),
            ("Non-Critical ward keyword", self.non_critical_keyword),
            ("Site compliance threshold (%)", self.site_threshold_pct),
            ("Complete vital set definition", " + ".join(self.set_readings) + ' (all five valid, non-zero, in one record)'),
            ("Unique visit identifier", " + ".join(self.visit_key)),
            ("Reporting cohort", self.cohort),
            ("Individual compliance model", self.compliance_model),
            ("Timestamp snap resolution (ms)", self.timestamp_resolution_ms),
            ("Text VisitNo policy (e.g. CMC)", self.text_visitno_policy),
            ("Original data modification", "Prohibited"),
            ("External upload", "Disabled"),
        ]


DEFAULT_CONFIG = ReportConfig()
