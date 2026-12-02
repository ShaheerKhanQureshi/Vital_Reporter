# Validation Rules

| Check | Behaviour |
|---|---|
| Not an .xlsx / corrupt zip / macros / zip-bomb / unsafe paths | Rejected at upload with a plain message |
| No worksheet with source columns | Error, nothing calculated |
| Missing mandatory column | `Required source column "X" was not found …`, nothing calculated |
| Duplicate header (source column) | Error |
| Similar but different header (e.g. `Vital Time`) | Warning, **not** mapped; the real column then counts as missing |
| Header not in row 1 / sheet not first / hidden sheet | Detected by column names; hidden sheets are read |
| Existing report sheet of the same name | Replaced; unrelated sheets untouched |
| Duplicate worksheet records | Identity = all 21 columns identical; multiset union (first sheet wins); relationship (disjoint / identical / contained / partial) reported |
| Same visit + same VitalTime in two sheets with different content | **Blocks** generation (identity cannot be proven) |
| Visit split across sheets (different records) | Records combined, warning |
| Repeated timestamp inside one sheet | Kept (legitimate); counted in `vitals_duplicate_in_stay` |
| Embedded repeated header row | Ignored, counted |
| Missing/invalid MRNo, or blank / zero / negative / fractional VisitNo | Rows unscorable, counted |
| Non-numeric text VisitNo (e.g. `CMC`) | **Retained verbatim, scored, flagged** (counts + warning); optional documented `exclude` policy |
| Priority 3 | Excluded (rows and visits counted) |
| Unknown priority | Visit unscorable |
| Invalid ward | Whole visit excluded |
| Missing / invalid AdmissionTime, missing / invalid discharge, negative LOS | Unscorable, separate counters |
| Some rows valid, others missing/invalid AdmissionTime or DISCHARGE_DATE | **Visit excluded** (`partial_timestamps`), never scored from the valid rows only |
| Conflicting site/priority/adm_no/admission/discharge | Excluded + counted |
| Unreadable VitalTime (not a serial, not NULL/blank) | **Visit excluded** (`invalid_vitaltime`); NULL/blank rows are simply not vitals |
| 1900 vs 1904 date system | Read from the workbook; both supported and tested; report keeps the source system |
| Excel row limit (1,048,576) | Tables roll over to continuation sheets (`<Month> Visits n`, `<Month> Set Visits n`, `<Month> Set Events n`); a banner states it; read-back verifies every row; nothing is truncated |
| Damaged workbook / malformed XML / entity bombs | Friendly failure, no output; entity expansion disabled |
| Vital at/before admission, after discharge | Counted; never timely |
| Any of the five reading fields missing | Vital-set sheet = *Not Available*, status Partially Completed (monitoring unaffected) |
| Negative / conflicting set count, duplicate set id, blank set id | Flagged; not counted as verified |
| Any reconciliation failure | No output published; status Failed |
| Output verification failure | Output deleted; status Failed |

Reconciliation checks: eligible = compliant + non-compliant; Σ site visits = eligible; Σ expected / actual / timely visit-level = site-level; compliant visit-level = site-level; each visit once; no visit in both categories; timely ≤ actual; no negative values; set checks when calculated.
Output verification (on a PRIVATE temporary file; publication happens only if every check passes): package valid; every unchanged source part has identical CRC32 and size; raw sheets present with unchanged visibility; report sheets exist; the written visit table is read back (exact columns, row count, sums, compliant count, Ward_Category / adm_no / ER exactly equal to the calculated source values); the written Site+Category summary is reconciled against the written visit table (visits, compliant, expected, actual, timely per group); no Excel error cells; charts: every series range equals the written site rows. Both report sheets are read back: monitoring (every visit row field-by-field, timestamps, site table values incl. status/compliance %), vital-set (site table, every visit row, every required-event row incl. missing events, or the explicit *unavailable* marker with no figures), all continuation sheets, worksheet row limit.


## Data Validation Assistant (engine 2.0)
Preflight is a COMPLETE scan (never a sample) of the whole workbook into a private staging database that the later generation reuses (fingerprinted by file checksum + mapping; a changed file or mapping re-stages). Findings are grouped, counted and shown as aggregates - never row by row.

| Class | Examples | Behaviour |
|---|---|---|
| Auto (A) | `MRNO` vs `MRNo`, `P1` vs `1`, header spacing, approved alias `loc_code`, previously approved profile mapping, invalid-ward visits (documented baseline policy) | Applied automatically and listed as resolved |
| Review (B) | unknown header, unverified `VISIT_DATE` -> AdmissionTime, header collision, ER vs loc_code conflict, unrecognised Priority values, worksheets with different layouts | Generation is blocked until a reviewer approves a mapping/policy (name + reason, audited) |
| Block (C) | mandatory field missing, unrecognised-Priority or missing-admission rate above 5% of visits, unprovable duplicate identity | Cannot be waved through; fix the file/mapping |

There is deliberately no "ignore all errors" action. Approving a column name never repairs the data: timestamps are still validated and conflicting/missing values still exclude the visit and are counted.

Zero eligible visits is a **Failed** run with a plain-language diagnostic (month mismatch, Priority parsing, ward exclusions, admission mapping, site validation ...); the reconciliation check "at least one eligible visit exists" fails, so `0 = 0 + 0` can never appear as a successful reconciliation.
