# Source Mapping (schema recognition, engine 2.0)

Module: `app/validation/schema_mapper.py` (pure, no I/O) + `app/validation/registry.py` (approvals + audit). Alias registry version **2** (engine 2.1).

| Level | Rule | Automatic? | Examples |
|---|---|---|---|
| A | Formatting only: case, spaces, underscores, hyphens | Yes, when unambiguous | `MRNO`, `mr_no`, `MR No` -> MRNo; `Vital-Time` -> VitalTime; `h_rate` -> HRate; `BLOOD PRESSURE` -> BloodPressure |
| B | Approved semantic alias (code change + version bump) | Yes, reported as an alias | `loc_code` -> ER; `Vital Date Time` -> VitalTime; `Ward Name` -> Ward_Category |
| C | Conditional: plausible but clinically different | **Never** without an approved source profile | `VISIT_DATE` / `Visit Date` -> AdmissionTime; `Site Name` -> ER; `Triage` -> Priority |
| I | Known non-mandatory glucose field | Ignored automatically (source untouched) | `BloodSugar`, `BloodSugar_M`, `RBS`, `Random Blood Sugar`, `Blood Glucose` |
| D | Unknown | **Never** (no fuzzy auto-mapping); candidates are listed for a human | `Patient_MRN` |

**Collisions.** Two headers that normalise to one field (`MRNo` + `MR_No`, or an exact duplicate) are never silently dropped: the field stays unmapped (blocking) until a reviewer picks one for the run. `ER` + `loc_code` together: ER is used, loc_code is staged and compared row by row; any visit whose values differ is excluded and counted (blocking until an explicit exclusion policy is approved, or fix the source).

**Level C workflow.** The assistant explains why the meaning may differ, shows the affected row count, and requires a reviewer name + reason. The approval is stored with: canonical field, original header, source-profile id (hash of the normalised header layout), status, reviewer, OS user, timestamp, reason, configuration/software/alias-registry versions, worksheet, file SHA-256 and a validation note. It applies **only** to that exact header layout, can be revoked (latest decision wins, revoked mappings are never applied), and is never trusted globally. No patient identifiers or readings are stored. Approval does not repair data: timestamps are still validated and visits with missing/conflicting values are excluded and counted.

**Dataset layouts (synthetic equivalents are tested; the real files were not available to this session)**
* Dataset A (`VITALS DATA OCT - NOV 1`): MRNo, ER, AdmissionTime already canonical; Priority `P1/P2/P3` (Oct) and numeric (Nov) both parse. No reading fields -> monitoring only, set metrics *Not Available*.
* Dataset B (`VITALS DATA AUG TO OCT`): MRNO (A), loc_code (B), VISIT_DATE (C - needs approval for this layout), five reading fields -> set metrics calculated once approved. No `adm_no` (optional, shown blank).
* The two exports are never combined automatically. Worksheets with different layouts inside one workbook require an explicit approval ("allow combining"), and overlap/duplicate checking still applies. Joining separate files on MRNo + VisitNo is not implemented.

Canonical fields: the 21 source columns plus HRate, RRate, Temp, Saturation, BloodPressure. Mandatory for monitoring: MRNo, VisitNo, ER, Priority, Ward_Category, AdmissionTime, VitalTime, DISCHARGE_DATE.


## Engine 2.1 additions
* Canonical fields now also include the machine counterparts `HRate_M, RRate_M, Temp_M, Saturation_M, BloodPressure_M`. A parameter has a usable source when its primary and/or its `_M` column is mapped (`H Rate`, `HRATE_M`, `h_rate_m` ... recognised by formatting normalisation). An unfamiliar `_M` column is **not** assumed to be machine data (unknown header, review).
* A level-C candidate for a field that is already mapped from an exact/alias column (e.g. `Triage` next to `Priority`) is shown as an informational alternate and does not block.
* **Include / Ignore / Exclude.** *Ignore Column* only stops a column being used; the source is never changed. Columns feeding a mandatory field or any of the five mandatory parameters (primary or `_M`) can never be ignored (server refuses; mapper reports `ignore_refused`), so a user cannot hide a mandatory parameter and still obtain a "complete" main result: with a parameter source missing the main result is **Not Verifiable**. *Exclude Records* is a different, policy-controlled action (Priority 3, invalid ward, approved exclusion policies with reviewer + reason in the audit log).
* Preflight shows a source-column table (header, mapped field, role, approval, action) and aggregate machine / primary-fallback / missing / disagreement counts across the whole file. No per-row prompts exist.
* Site Name / Triage / Visit Date require an approved source profile once per file layout; the approval is stored (no patient data), scoped to that exact header layout, auditable and revocable.
