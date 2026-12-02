# Investigation: VisitNo = "CMC"

Data: `VITALS_DATA_OCT.xlsx` (staged from the source with exact values). All numbers below were computed from the file, not assumed.

## Findings
| Item | Result |
|---|---|
| Rows whose VisitNo is the text `CMC` | **63** (all in worksheet `1-15 Oct `; none in the hidden sheet, none removed as duplicates) |
| Distinct visits (MRNo + `CMC`) | **22** – one per MRNo (22 distinct MRNo, 22 distinct MRNo+admission pairs) |
| Of which Priority 3 (excluded by rule, 3 rows) | 3 visits |
| **Eligible visits** (Priority 1/2, valid ward, admitted in October, discharged) | **19** (matches the benchmark's 19) |
| Internal consistency | Each `CMC` visit has a single AdmissionTime, discharge and ER across its rows → the key MRNo + `CMC` never merges two different admissions |
| Sites of the 19 | CHK 10, PIMS 3, HYD 2, K-5 2, NICH 2 (Non-Critical 16, Critical 3) |
| Effect on October results | 19 visits, 18 compliant, 7 expected / 60 actual / 59 timely vitals (12 have zero expected vitals). Overall compliance **76.7585 %** with them, **76.7542 %** without |
| Other columns of those 63 rows | VitalOrder and MaxVitalOrder are numeric (not `CMC`) |
| Same text elsewhere | `CMC` is also a legitimate **site code** (ER = `CMC`, 105,026 rows). The text also appears inside the numeric columns **VitalOrder** (3,324 rows with a numeric VisitNo) and **MaxVitalOrder** (3,653 rows; 6,696 rows in total have `CMC` in one or both columns), across many sites. So the text is a recurring contamination of numeric columns in the extract, not a one-off typo in 63 cells |
| Is a `CMC` visit a split of a numbered visit? | No: none of the 22 MRNo has a numbered-VisitNo row with the same AdmissionTime. For 15 of 22 MRNo there are other numbered visits (mostly 12/14 or 14), and in 4 cases the neighbours imply exactly one missing number (12 → ? → 14). That is only a hypothesis (the value may be 13); it is **not** applied. |

## Decision (implemented)
* The source value is **preserved verbatim** and used as the visit identifier: the key is `MRNo + VisitNo` with `VisitNo = "CMC"`. Nothing is guessed, repaired, renamed or dropped.
* The 19 visits are **scored** (as in the October benchmark) and **flagged**: counts appear in the GUI, the workbook validation summary and the warnings; the visit table shows `CMC` unchanged.
* No undocumented exclusion rule exists. `VisitNo` is treated as unusable only when blank/placeholder, zero, negative or fractional.
* An optional, documented alternative (`text_visitno_policy = "exclude"` in `app/config.py`, requires a new `CONFIG_VERSION`) removes such visits and counts them; it is tested but not the default. The regression report shows its effect (80,320 visits; compliance 76.7542 %).

## Recommended follow-up (owner action)
Ask the data owner of the extract why `CMC` appears in VisitNo/VitalOrder/MaxVitalOrder, and obtain the true visit numbers for the 22 visits. Until then the 19 scored visits carry a source-data caveat.
