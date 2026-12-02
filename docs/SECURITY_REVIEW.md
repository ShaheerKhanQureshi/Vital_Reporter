# Security Review of the Local Server (against the specification, section 32)

**Framework decision.** FastAPI/Uvicorn are *not* installed in the development sandbox and cannot be downloaded there (no network), so they could not be tested; shipping untested framework code in a healthcare tool would be worse than a small, fully tested alternative. The server therefore uses the Python standard-library `ThreadingHTTPServer`, with every control below implemented in `app/server.py` / `app/security/guard.py` and covered by `tests/unit/test_security.py`. Reproducible offline dependency handling is provided for the remaining packages (`scripts/make_wheelhouse.ps1`, `build_windows.ps1 -Offline`). If your organisation mandates FastAPI, `app/server.py` is the only module to replace; the engine is framework-independent.

| Requirement | Implementation | Verified by |
|---|---|---|
| Bind to 127.0.0.1 only | `ThreadingHTTPServer(("127.0.0.1", port))`, random free port | test_server_bound_to_loopback |
| No internet / no external services / no CDN / no analytics | all assets local; CSP `default-src 'self'`; page contains no `http(s)://` resources | test_page_has_no_external_resources_and_csp |
| Restrict Host and Origin | exact Host allow-list (`127.0.0.1:<port>`, `localhost:<port>`) → 421; Origin/Referer must equal the local origin for every POST | test_host_and_origin, test_cross_origin_post_rejected |
| Session mechanism vs unauthorised local requests | per-run `secrets.token_urlsafe(32)` required (constant-time compare) on every `/api` call; embedded only in the served page | test_token_required |
| CSRF on state-changing endpoints | token header (cannot be set cross-site) + Origin check + `application/json` content type required on JSON POSTs | tests above; 415 path |
| Upload validation | `.xlsx` extension, `PK` magic, `workbook.xml` present, macro parts rejected, 2 GB cap, truncated uploads rejected | test_upload_validation_and_full_job, test_macro_workbook_rejected |
| ZIP bomb / unsafe ZIP | member-count, path-traversal, per-member compression-ratio and total-size limits before any parsing | test_zip_bomb_rejected |
| Directory traversal / output paths | static root `realpath` containment; downloads only from the outputs folder; upload stored under random id, sanitised name | test_static_traversal_blocked, test_filename_sanitised, test_within |
| No macros / formula evaluation | only cached `<v>` values are read; nothing executed | design + reader |
| Sanitise text into HTML / formulas | UI uses `textContent` only; all report text written with `write_string` (strings never become formulas) | code review |
| Never log patient data | logs hold counts and exception *types*; exception messages are never logged or shown | code review of `jobs/manager.py` |
| No patient data in browser storage / dashboard | only aggregate counts are returned to the page | test_upload_validation_and_full_job (payload contains no "MRNo") |
| Controlled temp files + cleanup | per-job temp dir removed in `finally`; uploads/work folders removed on exit; `*.partial` output removed on failure/cancel | test_cancel_leaves_no_output |
| Worker isolation, cancellation and termination | Reports run in a separate worker process; Cancel sets a flag, then terminates (Windows: TerminateProcess) after a grace period; Exit terminates any worker; a crashed/killed worker is detected (state *failed*, no output); `CREATE_NO_WINDOW` on Windows | `WorkerProcess` tests, `scripts/smoke_http.py` (cancels a running worker) |
| Safe, explicit exit; no orphan processes | Exit button → `/api/exit`; **new:** heartbeat from the open page and an idle watchdog that stops the server ~15 min after the last page heartbeat when no job is running; single-instance lock | smoke test of `main()` (Linux) |
| Slow-client / stalled connection | handler socket timeout 120 s | code review (not load-tested) |
| No admin rights | per-user `%LOCALAPPDATA%` data folder | design |

**Residual risks / not claimed.** Other programs running as the same Windows user can read the files and the loopback port; uploaded copies and outputs are not encrypted at rest; outputs are retained until deleted; the download link carries the session token in its query string (loopback only); no penetration test, load test or Windows-specific test has been performed; being offline does not by itself make the tool regulatory-compliant.


## Addendum - engine 2.0.0
* New endpoints (`/api/preflight`, `/api/mapping/*`, `/api/policy/approve`, `/api/audit`) sit behind the same Host/Origin/token/JSON-content-type guard; column names sent by the client are re-validated against the uploaded file, and canonical fields against a fixed list.
* Registry and audit log hold field names, reviewer, reasons, counts, checksums - never patient values; files are chmod 600 where supported (Windows: per-user LOCALAPPDATA ACL).
* Staged patient data (`work/stage_*.sqlite`) exists only while a file is loaded; it is deleted on Change File, on cancel (half-built stage), and on exit (smoke-tested).
* Download endpoint serves only files recorded as verified outputs of a completed/partial job, by index, inside the outputs folder.
* The management workbook writes all text with `write_string` (no formula injection) and contains authorised patient identifiers only on the Patient Visit Detail sheet.
* Reviewer identity is self-declared (no authentication) - see limitations.


## Addendum - engine 2.1.0
* New endpoint `/api/column/ignore` uses the same guard; the header is re-validated against the uploaded file and columns feeding mandatory fields / mandatory parameters are refused server-side (not only in the GUI).
* Machine / primary comparisons are aggregated in memory during preflight and generation; no per-row data is logged or sent anywhere. Audit entries carry counts, policies and checksums only.
* Management workbook text still goes through `write_string` (no formula injection); the new Repeat Visit Review sheet contains patient identifiers like the detail sheet and is documented as such.
