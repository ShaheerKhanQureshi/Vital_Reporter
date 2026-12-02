# Technical Documentation

## Architecture
```
run_app.py -> app/main.py (single-instance lock, free port, browser launch, clean shutdown)
app/server.py            stdlib ThreadingHTTPServer, token/Host/Origin guard, upload, job API
app/security/guard.py    Host/Origin/token, filename + path + xlsx validation
app/jobs/manager.py      one job at a time; each report runs in a separate WORKER PROCESS (app/jobs/worker.py);
                         cooperative cancel flag, then terminate/kill; crash detection; temp + partial-output cleanup
app/services/generate.py inspect -> stage -> reconcile -> calculate -> write -> merge -> verify
app/excel/reader.py      streaming OOXML reader (lxml iterparse, zip-safety, cached values only)
app/services/staging.py  header detection by exact names; rows -> temporary SQLite (+ row hash, normalised keys)
app/services/reconcile.py multiset record reconciliation of overlapping worksheets
app/services/analysis.py visit construction, exclusions, aggregation, reconciliation checks
app/calculations/        timeutil (ms arithmetic), classify (wards), monitoring (Report 1), sets (Report 2)
app/excel/report_writer.py XlsxWriter (constant_memory) report sheets + native charts
app/excel/package.py     package-level merge into a copy of the source workbook
app/excel/verify.py      read-back verification of the output
app/models/setschema.py  approved set mapping; app/config.py controlled settings (versioned)
frontend/                local HTML/CSS/JS (no external resources)
```
**Deviation from the recommended stack:** the backend uses the Python standard library HTTP server instead of FastAPI/Uvicorn, which could not be installed or tested offline; the controls are reviewed requirement-by-requirement in `SECURITY_REVIEW.md`. It can be swapped behind `app/server.py` without touching the engine. OpenPyXL is used only by the tests; the application reads with its own streaming reader and writes with XlsxWriter + OOXML merge.

## Output workflow (atomic)
`generate()` writes everything into a private job directory: staging DB → report parts → merged workbook → **read-back verification** on that private file → cancel check → `publish_atomic()` (copy next to the destination, `os.replace`). A cancelled, failed or unverified run therefore leaves nothing at the destination and never touches a pre-existing destination file. A locked destination (Excel holding it open on Windows) is detected with an exclusive-open probe and reported with a clear message. Cancellation: cooperative flag (checked between batches, per row group in the writer, per package member) then process termination after a grace period; the job directory and any `*.partial` copy are removed.

## Excel row limit strategy
`PagedTable` (report_writer) rolls tables over to continuation worksheets before row 1,048,576: monitoring visits → `<Month> Visits 2…`; set visits → `<Month> Set Visits 2…`; set events → inline after the visit table when they fit, otherwise `<Month> Set Events 1…`. Banners and warnings name the continuation sheets; the verifier reads all of them and rejects any sheet beyond the limit or any missing row. Stale continuation sheets of a previous run are removed on regeneration. The limit is a parameter so the path is tested with tiny limits (a limit smaller than the fixed summary block cannot be paged and is rejected by verification). Sheet names are capped at 31 characters. Memory: source rows stream into SQLite; report rows stream to disk (XlsxWriter constant-memory); the visit list (not raw rows) is held in memory (~100 MB for 80k visits).

## Why an OOXML package merge
Loading/saving a 155 MB workbook with OpenPyXL would exhaust memory and can drop unsupported features. Instead the report sheets are generated in a small side workbook and injected into a copy of the source package. Unchanged parts are streamed through byte for byte (verified by CRC32/size); only `[Content_Types].xml`, `workbook.xml`, `workbook.xml.rels`, `styles.xml` (styles appended, indices shifted in the new sheets only), `docProps/app.xml` are rewritten, `calcChain.xml` is dropped. A previous report sheet with the same name is removed together with the parts it exclusively owns. The window opens on the first original tab (the original `tabSelected` flag is deliberately not edited, to avoid byte changes in the raw sheet).

## Measured performance (this development sandbox: 1 CPU, ~4 GB RAM, Python 3.12, October input 155 MB / 837,314 raw rows)
| Stage | Seconds |
|---|---:|
| Read + stage to SQLite (both worksheets) | 93.7 |
| Reconcile worksheets | 3.8 |
| Visit calculation (80,339 visits) | 4.1 |
| Write report sheets (XlsxWriter) | 7.9 |
| Package merge (copy ~1.2 GB uncompressed) | 15.4 |
| Verification (read-back, incl. site/visit reconciliation) | 9.7 |
| **Total** | **137.4** |
Peak resident memory of the Python process: ~200 MB. Output 81.1 MB. Windows timings were not measured.

## Tests
`python -m unittest discover -s tests -t .` – unit (monitoring boundaries, sets, security), integration (pipeline, sheets, schema errors, full generation, source preservation, cancel). `tests/regression/test_october.py` (set `CLVCR_RUN_REGRESSION=1`) reproduces the October benchmark. Fixtures are synthetic.

## Limitations / open items
See `PRODUCTION_REVIEW_REPORT.md` (authoritative list). In short: Windows exe and desktop-Excel checks outstanding; Report 2 unvalidated on real data (Model C not implemented); Timely / Missing-Late definitions inferred from the October report (verified on all visits and independently re-implemented, but confirm with the report owner); the visit-table header cannot be frozen (sits below the summary; AutoFilter provided); text date values are treated as invalid, never silently parsed; partial-month cutoff restricts admissions only.
