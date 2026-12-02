# Production Review Report (engine 1.2.0 / configuration 2026.3)

Scope of this round (as instructed): **software only**. No October/November report was produced or analysed for this round, and the combined October–November dataset mentioned in the brief was not available in the workspace (it was withdrawn as a mistake). The existing October regression is re-run only as a software regression test.

Legend: **VERIFIED** = automated test executed and passed in this environment (Linux, Python 3.12) · **PARTIAL** = implemented and tested, with a stated gap · **UNAVAILABLE** = deliberately not calculable · **NOT TESTED** = not executed.

## 1. Preserved approved calculations – VERIFIED
The October regression test (`tests/regression/test_october.py`, gated by `CLVCR_RUN_REGRESSION=1`) was re-run after all changes: exact match on every visit and site total (80,339 / 61,667 / 18,672 / 250,857 / 501,176 / 396,908 / 32 groups). Reference totals are only in the test and the regression report, never in the engine. The independent oracle tests (hand-computed + 6,000 randomised visits) and `scripts/independent_october_check.py` (earlier round) remain valid; the calculation module `app/calculations/monitoring.py` was not changed. Source LOS, GapMinutes, AllowedMinutes, RowResult, ComplianceCheck, VITAL_COMPLIANCE_VISIT and MaxVitalOrder are still never used.

## 2. Defects
| ID | Item | Status | How |
|---|---|---|---|
| A | Atomic output, cancellation, locked destination | **VERIFIED** | Output is built, merged and read-back-verified at a private path; `publish_atomic()` (copy + `os.replace`) runs only after every check passes and a final cancel check. Tests: cancel before verification, cancel at publish, forced verification failure keeps an existing destination, locked destination (simulated `PermissionError`; **real Windows file lock not tested**), cleanup of temp dirs |
| B | 1900/1904 date systems; timestamp validation | **VERIFIED** | `date1904` read; identical results in both systems; report keeps the system and read-back converts back; documented exception policy: partially missing/invalid admission or discharge → visit excluded, conflicting dates excluded, unreadable VitalTime → visit excluded, vitals before/at/after counted and never timely, negative LOS excluded. Confirmed beforehand that October contains 0 such ambiguous visits, so the verified results are unchanged |
| C | Windows smoke-test failure | **PARTIAL** | Root cause: the old PowerShell exit call sent no JSON content type/body (server returns 415). Replaced by `scripts/smoke_http.py` (token, Origin, JSON content type, upload, validation, background generation, download, cancel of a running worker, shutdown, no orphan; Windows-safe PID check) which **passes against the source build on Linux** and is called by `verify_build.ps1`. **The exe was NOT built or run on Windows** |
| D | Output reconciliation | **VERIFIED** | Both report sheets are read back independently: every visit row field-by-field, timestamps, site table (counts, status, compliance %), written site vs written visit table, vital-set site/visit/event tables (missing events included) or the unavailable marker with no figures, chart ranges, headers, row limit. Tamper tests (changed status, dropped row, changed set count, broken chart range, changed site status) are all detected; failure deletes nothing at the destination because nothing was published |
| E | Worker / localhost security | **VERIFIED (Linux)** | Reports run in a separate process; cancel = cooperative flag then terminate/kill after a grace period; exit terminates workers; crash detection; request-size/content-type limits, token, Host/Origin, path validation unchanged; malformed/truncated XML and entity-bomb tests. Not penetration-tested |
| F | Large workbooks / row limits | **VERIFIED** | Overflow strategy (continuation sheets) tested with reduced limits for visit, set-visit and set-event tables; synthetic 240,000-row workbook: 30 s, 170 MB peak, all checks pass. A real >1,048,576-row output was **not** generated (would need ~1M visits); the path is exercised through the limit parameter |

## 3. Vital Set Compliance – UNAVAILABLE for real data / VERIFIED on synthetic data
No set-level source dataset was provided, so **no real set calculation exists** and none was invented. The schema-driven engine (Models A and B) and reports are tested end-to-end on synthetic data: exactly 4 sets, exactly 5, 6, missing event, late event, duplicate set ids, blank ids, component rows that must not become sets, rows without an event identifier, missing schema → *Cannot Calculate*, schema naming absent columns → unavailable. The five-sets rule and the event-to-obligation mapping remain **proposals pending clinical approval**; Model C is not implemented. Monitoring compliance and set completeness stay separate metrics.

## 4. Monthly workbooks – VERIFIED (synthetic)
One combined source → one independent workbook per month (the month is chosen in the GUI). Rule: raw AdmissionTime month; LOS never truncated; encounters never split; overlapping worksheets reconciled by record identity. Tested with a visit admitted on 31 October and discharged in November (counted once, in October, with full LOS) and with duplicate hidden sheets.

## 5. Tests
`python -m unittest discover -s tests -t .` → see `test_results/`. Additional gated tests: `CLVCR_RUN_REGRESSION=1` (October), `CLVCR_RUN_SLOW=1` (large workbook), `CLVCR_RUN_SMOKE=1` (launch/background job/cancel/shutdown against the real app process).

## 6. Not tested / open (blocking production use)
1. **Windows**: exe build, windowless launch, browser opening, file locks, SmartScreen, shutdown – NOT TESTED. Use `scripts/build_windows.ps1` and `.github/workflows/windows-build.yml`; `verify_build.ps1` runs the smoke test on the exe.
2. **Microsoft Excel**: report never opened in Excel – NOT TESTED (`scripts/excel_verify.ps1` automates it). LibreOffice opened an earlier real output only.
3. Real set-level data and clinical approval – missing.
4. FastAPI not used (documented in `SECURITY_REVIEW.md`).
5. Timely / Missing-Late definitions were inferred from the October report (earlier round) – owner confirmation outstanding.
6. Source-data caveats: text `CMC` in VisitNo (retained, flagged) – see `CMC_VISITNO_INVESTIGATION.md`.
7. Pinned PyInstaller unverified; no load/penetration testing.


---
## Update - engine 2.0.0
The "Models A/B, five sets per event" vital-set approach described above is **obsolete and removed**. The approved definition is one complete set = five valid readings in one record (see `CALCULATION_METHODOLOGY.md`). New in 2.0: Priority parser fix, schema mapper, mapping registry/audit, preflight + Data Validation Assistant, three-sheet standalone workbook, GUI failed-state fix. See `CHANGE_REPORT.md` and `KNOWN_LIMITATIONS.md`.
