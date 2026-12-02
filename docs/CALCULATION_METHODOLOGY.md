# Calculation Methodology

All arithmetic uses exact **integer milliseconds** derived from the raw Excel date serials (epoch 1899-12-30, no timezone conversion). Serials are rounded to the nearest millisecond (the source is millisecond-resolution) so that an exact 120:00.000-minute gap is never misread as late through floating-point noise; one second late is still late. Nothing is rounded before a comparison.

## Excel date systems
The workbook's `date1904` flag is read. 1900 system: epoch 1899-12-30. 1904 system: serial + 1,462 days is converted to the same internal millisecond scale, so one visit gives identical results in either system (tested). The management workbook is a NEW standalone file and always uses the standard 1900 date system; serials are written from the exact internal milliseconds and verified by independent read-back.

## Month inclusion rule (combined sources)
A visit belongs to the month of its **raw AdmissionTime** (month boundaries inclusive of the last millisecond), whatever the discharge date. LOS is never truncated at a month boundary and a patient encounter (MRNo + VisitNo) is never split between months. Running the application once per month on the same combined source gives independent workbooks; overlapping/duplicate worksheet records are counted once (reconciliation) so nothing is inflated. Each output is a separate management workbook (three sheets; no raw data sheets and no copy of the source).

## Eligibility (per `MRNo + VisitNo`)
1. Reconcile worksheets (duplicates removed only when the complete 21-column record is identical; see VALIDATION_RULES).
2. Rows whose Priority is 3 (int, float or text) are dropped before visit construction. A visit whose rows are all Priority 3 is a "Priority 3 visit". A visit with both Priority 3 and 1/2 rows keeps its 1/2 rows (October policy) and is counted/flagged. Priority values are normalised by `parse_priority` (1, 1.0, "1", P1, p1, " P1 " -> 1; same for 2 and 3). Any other value (blank, 0, 4, 1.5, PX, "P 1") is UNRECOGNISED: it is never defaulted, the visit is not scored, and the preflight blocks generation until a reviewer approves an explicit exclusion policy (or the rate is so high that only a source/mapping fix is accepted).
3. Any invalid `Ward_Category` (NULL, 0, empty, missing, null placeholder) among the kept rows excludes the **whole visit**.
4. Conflicting ER (site), Priority, adm_no, AdmissionTime or DISCHARGE_DATE among the kept rows excludes the visit (flagged; never assigned arbitrarily).
5. **Timestamp exception policy (visit level).** AdmissionTime, DISCHARGE_DATE and every VitalTime are validated for every kept row of the visit. A visit is scored only when its visit-level timestamps are unambiguous:
   * all rows missing/invalid AdmissionTime or DISCHARGE_DATE → unscorable (missing and invalid counted separately);
   * **some rows valid and others missing/invalid → excluded** (`visits_excluded_partial_timestamps`) – never scored from "convenient" rows;
   * several different valid admission or discharge values → excluded as conflicting metadata;
   * negative LOS → excluded;
   * a VitalTime that is neither a date serial nor a NULL/blank placeholder → visit excluded (`visits_excluded_invalid_vitaltime`); NULL/blank placeholder rows ("no vitals recorded") are not vitals and do not make a visit ambiguous;
   * vitals before admission / at admission / after discharge are counted and are never timely.
   Text dates are never parsed or guessed. Valid serials: 1900 system ≥ 61 (1900-03-01) and ≤ 2,958,465; the 1904 system is supported (below).
6. Cohort: raw AdmissionTime within the selected month (and ≤ cutoff when given). LOS is not truncated at month end.
7. VisitNo: numeric values are normalised to digits; **non-numeric text (e.g. `CMC`, 63 rows / 19 eligible visits in October) is retained verbatim as the visit identifier, scored and flagged** (see `CMC_VISITNO_INVESTIGATION.md`). Only blank/placeholder, zero, negative or fractional VisitNo rows are unscorable. The optional policy `text_visitno_policy = "exclude"` is documented and tested but is not the default.

## Category and interval
Classification is case-insensitive, but the Ward_Category shown in the visit table is the **exact source string** (no lower-casing, trimming or other change). For visits with several wards the column shows the first Critical ward value (source order), and an appended column `Ward_Category (all source values)` lists every distinct exact value.
Ward containing `observation` (case-insensitive) → Non-Critical (240 min); any other valid ward → Critical (120 min). Several valid wards in one visit → Critical if any is Critical (documented October assumption, flagged).

## Per-visit monitoring (implemented in `app/calculations/monitoring.py`)
| Quantity | Definition |
|---|---|
| Calculated LOS Hours | (DISCHARGE_DATE − AdmissionTime) / 3,600,000 ms |
| Expected | `floor(LOS / interval)` |
| Actual | number of valid raw `VitalTime` records (duplicates, at-admission and out-of-stay records included) |
| In-stay vital | AdmissionTime < VitalTime ≤ DISCHARGE_DATE |
| Timely | in-stay vitals whose gap from the previous in-stay vital (the first from admission) is ≤ interval |
| Late interval | any such gap, or the final gap to discharge, > interval |
| Missing/Late | `min(Expected, max(Expected − Timely, Σ (ceil(gap/interval) − 1) over late intervals))` |
| Compliant | `Timely ≥ Expected` **and** no late interval; Visit Compliance % = 100 or 0 |

Zero-expected visits with no violated interval are **Compliant** (official baseline, unchanged). Supplementary metrics (visits with ≥1 expected vital and compliance among them) are displayed separately with their own denominator.

**Provenance of the Timely and Missing/Late definitions.** The October methodology text describes them only in words. They were reverse-engineered from the supplied report and verified: with these definitions every one of the 80,339 reference visits matches on Expected, Actual, Timely, Missing/Late and Status (see `OCTOBER_REGRESSION_REPORT.md`). The alternative `floor` form of the slot term gives the same October result; `ceil−1` is used because a gap of exactly `k × interval` is satisfied by the vital at the end of the gap. This is the one place where a historical definition was inferred – confirm it with the report owner.

## Site + Category
Visits, Compliant, Non-Compliant = visits − compliant, Average LOS = mean of visit LOS (each visit once), Expected/Actual/Timely = sums of visit values, Compliance % = Compliant / Visits × 100, Status = Compliant if ≥ 50 % (exactly 50 % compliant). Critical and Non-Critical are never mixed. Sites are those present in the eligible data (site = `ER`).

## Main metric: Window-Based Timely + Complete Five-Parameter Compliance (W1.0, engine 2.1)
Historical Monitoring v1 (above, unchanged, `monitoring.py`) and this method are **different** and reported side by side. They are not interchangeable and their percentages are not directly comparable; the October baseline is not overwritten.

**Expected checks** E = FLOOR((Discharge - Admission) / interval), per visit (Critical 120 min, Non-Critical 240 min; Critical/Non-Critical still comes from the ward, never from priority). MaxVitalOrder and average LOS are never used.

**Required window k** = (Admission + (k-1) x I, Admission + k x I], k = 1..E, anchored to admission. A missing/late first vital or a first VitalOrder of 2 never shifts a window. A reading exactly on a deadline belongs to the window that ends there (half-open intervals, no double assignment); one second later belongs to the next window. A reading at admission is an Initial/Admission Assessment, never a scheduled check. Readings after discharge are ignored. Readings in the final partial interval (after window E, before discharge) create no due check under FLOOR and are credited to no window (counted and reported separately). *A policy decision is required if management wants that fragment to count as another due check.*

**Five mandatory parameters:** HRate, RRate, Temp, Saturation, BloodPressure. HRate/RRate/Temp/Saturation: finite number > 0. BloodPressure: `systolic/diastolic`, both > 0; malformed text is never repaired. No normal ranges. **BloodSugar / RBS (and `_M` glucose) is never read, never counted and cannot substitute a parameter**; its presence does not exclude a visit; a glucose-only row is not a monitoring record.

**Machine-first source selection** (per row and parameter): valid machine `_M` value -> selected; else valid primary value -> selected (fallback); else Missing. Both valid and different -> machine selected, disagreement counted. Never averaged, never double counted, originals untouched. Source = Machine / Primary fallback / Missing is aggregated for audit. `_M` is treated as Machine only for the five recognised fields; an unfamiliar `_M` column is an unknown header needing review. This is a reporting preference, not a guarantee that machine values are error-free. Cell colours are never used.

**Window completeness.** Union of distinct valid parameters over all rows of the same visit whose timestamp lies in the window. Repeats never exceed one; same-timestamp rows are combined (not conflicts, not collapsed); readings of other windows never repair a window. **Set Completion Time** = timestamp of the row at which the fifth distinct parameter became available (Not Available if never). *Limitation: the source has no trusted encounter id, so this is a window-based reporting convention, not proof of one clinical assessment. No extra assembly time limit is applied; a clinically approved maximum spread would be a separately versioned policy.*

**Counts.** T = windows complete (all five parameters) by their deadline. Because rows are assigned to windows by deadline, *Complete five-parameter windows = Timely + Complete windows by construction* (the two columns are kept for a future approved policy and the verifier asserts the equality). Every expected window is accounted exactly once: complete + incomplete (records but not complete) + missing (no mandatory-parameter record) = E.

**Main fulfilment** = T / E (display `T / E`, e.g. **8 / 17 = 47.06%**). **Patient status (all-or-nothing):** E = 0 -> *Not Due* (fulfilment N/A, excluded from the main denominator); T = E -> *Compliant* (100%); T < E -> *Non-Compliant* (0%); a mandatory parameter source column absent -> *Not Verifiable* (main result never shown as zero).

**Site main compliance %** = Main Compliant due visits / due visits (E >= 1), per Site + Category; threshold 50%. Due = Main Compliant + Main Non-Compliant; Due + Not Due = eligible visits. It is not timely readings / expected readings.

**Supplementary, diagnostic only:** first post-admission vital, delay in minutes, "within 30 minutes" indicator (not a requirement, not a grace period, schedule not shifted); admission-time record counts; VitalOrder sequence-gap flag; machine / primary / disagreement counts.

**Why results change.** Historical counts recorded vitals and the gaps between them (and treats zero-expected visits as compliant); the main method asks whether every admission-anchored window holds all five parameters (and excludes zero-expected visits). Expect different percentages for the same visits.

**Decisions awaiting management / clinical approval** (documented defaults, not facts): treatment of the final partial fragment; positional/union convention without an encounter id; machine-first preference; counting only rows with >= 1 valid mandatory parameter as monitoring records for "windows with records"; no threshold semantic beyond the existing 50%.

### Superseded
The engine-2.0 row-level five-reading logic (`app/calculations/sets.py`, positional event matching) is retained for reference/tests only and is no longer used by the report.
