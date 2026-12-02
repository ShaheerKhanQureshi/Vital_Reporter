# Change report - engine 2.1.0 (config 2026.5), from 2.0.0

## Methodology change (documented in CALCULATION_METHODOLOGY.md)
Main compliance is now **Window-Based Timely + Complete Five-Parameter Compliance W1.0**: admission-anchored windows (A+(k-1)I, A+kI], union of distinct valid parameters per window, machine-first source selection with primary fallback, BloodSugar excluded, E = FLOOR(LOS / interval), main ratio T / E, all-or-nothing patient status, Not Due excluded from the main denominator, site main % = compliant due visits / due visits. Historical Monitoring v1 is unchanged and reported separately.

## Added / changed
* `app/calculations/windows.py` (new engine); `sets.py` retained only as legacy reference; `monitoring.py` untouched.
* Schema mapper: machine fields, `Vital Date Time`/`Ward Name` aliases (B), `Site Name`/`Triage`/`Visit Date` conditional (C), glucose fields known-ignored (I), user ignore with protected columns, informational alternates; alias registry v2.
* Staging: machine fields staged; parameter coverage = primary and/or `_M`.
* Analysis: window result per visit, main status, site aggregates, new reconciliation invariants (due + not due = eligible, every window accounted once, window E == historical E, visit = site sums).
* Report: sheets `Main Compliance`, `Five-Parameter Sets`, `Patient Visit Detail` (36 columns, `T / E` formulas, colour-coded statuses), supporting `Repeat Visit Review`; independent read-back verification rewritten.
* Preflight: source-column include/ignore/review table, aggregate machine/primary/disagreement counts; server endpoint `/api/column/ignore`.
* GUI: columns table, main vs historical KPIs; status labels unchanged.
* Tests: 213 pass (was 162): new `test_windows.py` (32), `test_november.py` (19), updated integration tests.

## Defects/risks addressed
Row-level conflicts for same-timestamp complementary rows (now combined); positional record-to-check matching replaced by deadline windows; first vital no longer shifts obligations.

## Not done / outstanding
See KNOWN_LIMITATIONS.md (real data, October regression, Windows build and Excel check not performed; window-level audit export file not implemented).

## Run on Windows
1. Python 3.12 x64. 2. `powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1`. 3. Double-click `dist\ChildLifeVitalCompliance\ChildLifeVitalCompliance.exe`. 4. `scripts\excel_verify.ps1 -Report <file> -Month November`. Development: `pip install -r requirements.txt` then `python run_app.py`.
