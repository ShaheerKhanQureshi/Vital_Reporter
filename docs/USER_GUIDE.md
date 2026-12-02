# User Guide (non-programmers)

## Start
1. Double-click **ChildLifeVitalCompliance.exe** (no command window; Windows may show a SmartScreen warning because the file is not code-signed - choose *More info -> Run anyway* if IT approves).
2. Your browser opens the page at `http://127.0.0.1:<number>/` (reachable only from this computer).

## Steps in the page
1. **Select Excel File** - only `.xlsx`. Your original is never changed.
2. **Smart Preflight** runs automatically: the whole workbook is scanned once (a few minutes for very large files) and a dashboard shows worksheets, reporting months, mapping status, Priority formats (P1/P2/P3/unknown counts), whether the five reading fields exist, errors/warnings and **Ready to generate: Yes / Needs Review / No**.
3. **Source columns** table: each detected header with its mapped field and role. *Ignore Column* is offered for optional columns only; mandatory fields and the five vital parameters (primary or `_M`) are marked *Required*.
4. **Data Validation Assistant** lists problems in three groups: *Must block*, *Requires your review*, *Resolved automatically*. Type your **reviewer name**, then for each open item give a short reason and choose an action:
   * *Accept verified mapping / Save approved mapping* - e.g. confirm that `VISIT_DATE` really is the admission time in this export. Saved for this exact file layout only; can be revoked.
   * *Use selected column for this run* - when two headers collide.
   * *Exclude under an explicitly approved policy* - only for small, explained exclusions (e.g. a few visits with an unrecognised Priority). Large rejection rates (>5%) cannot be excluded: fix the file or mapping.
   * *Change File*, *Retry Validation*, *Keep unresolved*.
5. **Reporting Months** - tick one or more months; one separate workbook is created per month. For a partial month set the optional cutoff (the latest date in the file is shown).
6. **Generate Reports** - an 11-step list shows where the run is, with elapsed time (no invented remaining-time). *Cancel Safely* stops and leaves no output.
7. **Result** banner: **Completed**, **Partially Completed** (monitoring done; vital-set metrics Not Available), **Needs User Review**, **Failed** or **Cancelled**. A *Download* button appears only for a verified workbook. KPI tiles appear only when a verified workbook exists. If nothing eligible was found you get a diagnostic, never an empty "success".

## The workbook (three primary sheets per month + one supporting sheet, no raw data)
* `<Month> Main Compliance` - Monitoring and Main Compliance Summary: KPI tiles, Site + Category table, **Main compliance % = compliant due visits / due visits** (Not Due visits excluded), historical monitoring shown separately for comparison, 50% status, two charts, methodology.
* `<Month> Five-Parameter Sets` - per Site + Category: expected required windows, windows with records, complete / timely + complete / incomplete / missing windows, machine-preferred vs primary-fallback readings, disagreements, charts. If a mandatory parameter has no source column it says **Not Verifiable**.
* `<Month> Patient Visit Detail` - one row for every eligible MRNo + VisitNo with the main ratio (e.g. `8 / 17`), fulfilment %, binary patient status (green Compliant / red Non-Compliant / grey Not Due / amber Not Verifiable), historical status, first-vital timing, machine/primary flags, a short failure reason. Contains patient identifiers. Continues on `<Month> Visit Detail 2`, ... if Excel's row limit is ever reached.
* `<Month> Repeat Visit Review` (supporting sheet) - patients with two or more Non-Compliant *due* visits, one row per such visit with reasons.
Machine (`_M`) readings are used first and primary values are the fallback automatically; counts of differences are summarised, never asked row by row. BloodSugar is ignored.
No panes are frozen; everything scrolls normally.

## Files the app keeps (local only, `%LOCALAPPDATA%\ChildLifeVitalCompliance`)
`registry\mapping_registry.json` (approved column mappings, no patient data), `registry\audit_log.jsonl` (decisions and counts, no identifiers), `outputs\` (reports), `logs\app.log`. Staged patient data in `work\` is deleted when you change file or exit.

## Exit
Click **Exit Application**.

## Troubleshooting
| Message | Action |
|---|---|
| Required source field "X" was not found | The export lacks a mandatory column. Use *Change File* or map a candidate column in the assistant. |
| Output workbook is open or locked | Close the existing report in Excel, then *Retry* (or run again; a new file name is used when the old one exists). |
| Needs User Review | Resolve the listed items; nothing was published. |
| Failed - no eligible visits | Read the diagnostic (month mismatch, Priority, ward, admission mapping ...). |
| Verification failed | A built-in cross-check did not pass; nothing was published. Send `logs\app.log` (no patient data). |
