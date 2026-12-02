# Data Dictionary

## Source columns (exact names, original order; preserved unchanged in the raw worksheets)
| # | Name | Used for calculation? | Notes from the October audit |
|--:|---|---|---|
| 1 | MRNo | Yes (visit key) | Numeric in the source; read via integer text, never float; identifiers keep leading zeros when text |
| 2 | VisitNo | Yes (visit key) | Numeric, or non-numeric text kept verbatim (`CMC` in 63 rows / 22 visits / 19 eligible; see CMC_VISITNO_INVESTIGATION.md) |
| 3 | adm_no | Display only | Conflicts within a visit make it unscorable |
| 4 | ER | Yes (Site) | |
| 5 | Priority | Yes (3 excluded) | integer; text "3" handled identically |
| 6 | Ward_Category | Yes (category) | contains NULL/0 placeholders in 16 rows |
| 7 | VitalOrder | No (preserved) | contains text `CMC` in some rows |
| 8 | MaxVitalOrder | No (preserved) | contains text `CMC` in some rows |
| 9 | CheckType | No (preserved) | source labels such as "Considered #1 …", "DISCARDED (P2 1st set)", "IGNORED (P3 …)" – source scoring labels, **not** set counts |
| 10 | AdmissionTime | Yes | Excel serial, millisecond resolution |
| 11 | GapMeasuredFrom | No | |
| 12 | VitalTime | Yes | Excel serial; text `NULL` in rows flagged "NO VITALS RECORDED" |
| 13 | GapMinutes | No | |
| 14 | AllowedMinutes | No (never used) | |
| 15 | IsLastSet | No | name suggests sets but is a per-row flag, not a verified set schema |
| 16 | DISCHARGE_DATE | Yes | text `NULL` when not discharged |
| 17 | MinsToDischarge | No | |
| 18 | LOS | No (never used) | |
| 19 | RowResult | No | |
| 20 | ComplianceCheck | No | |
| 21 | VITAL_COMPLIANCE_VISIT | No | |

## Workbook structure observed (VITALS_DATA_OCT.xlsx)
* `1-15 Oct ` (visible): header row 2, columns B–V, 546,081 data rows – despite its name it holds the whole month (118,416 visit identifiers).
* `16 - 31 Oct` (hidden): 291,233 rows – **every record is identical to a record in the first sheet** (fully contained; counted once). Determined by record identity, not hard-coded.
* `October Site Vital Compliance`: an older formula-based report sheet (≈545 MB XML). Because it has the generated report's name it is replaced; all other parts are byte-preserved.
* One repeated header row sits inside the data of the first sheet; it is detected and ignored (reported).

## Report columns
Visit table (18 columns, exact order): MRNo, VisitNo, adm_no, ER, Priority, Site, Ward_Category, Category, AdmissionTime, DISCHARGE_DATE, Calculated LOS Hours, Interval Hours, Expected Vitals, Actual Vitals, Timely Vitals, Missing/Late Vitals, Visit Compliance %, Visit Status. Site summary (13 columns) and set report columns follow the specification.
Ward_Category in the output is the exact source value (first Critical ward for mixed-ward visits); the appended column `Ward_Category (all source values)` (column S, after the 18 specified columns) lists all distinct exact values.

## Vital-set source fields (needed for the vital-set sheet)
Five fields, all required together: `HRate`, `RRate`, `Temp`, `Saturation`, `BloodPressure` (`120/80` text). The previous set-schema file (`set_schema.json`, Models A/B, five sets per event) is **retired**: it is no longer read. If any of the five is absent the vital-set sheet says *Not Available* and every set figure reads *Not Available* (never zero). Definition: `docs/CALCULATION_METHODOLOGY.md`.

`adm_no` is displayed when present but is optional (the Aug-Oct export has none); it is not part of the visit key.
