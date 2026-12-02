# October regression report

Engine output compared with the completed October workbook (benchmark only; never forced to match).

## Production policy (text VisitNo such as 'CMC' retained and flagged)

| Metric | Engine | Reference | Match |
|---|---:|---:|:--:|
| eligible_visits | 80,339 | 80,339 | yes |
| compliant | 61,667 | 61,667 | yes |
| expected | 250,857 | 250,857 | yes |
| actual | 501,176 | 501,176 | yes |
| timely | 396,908 | 396,908 | yes |
| site_category_groups | 32 | 32 | yes |

Visits compared: 80339. Only in engine: 0. Only in reference: 0.
Site+Category rows with any difference: 0.

| Visit-level field | Mismatching visits |
|---|---:|
| site | 0 |
| category | 0 |
| interval_hours | 0 |
| expected | 0 |
| actual | 0 |
| timely | 0 |
| missing_late | 0 |
| status | 0 |
| los_hours | 0 |
| adm_no | 0 |
| ward_exact_vs_reference_display | 1257 |
| ward_case_insensitive | 15 |

## Optional alternative policy 'exclude' (shown for comparison only)

| Metric | Engine | Reference | Match |
|---|---:|---:|:--:|
| eligible_visits | 80,320 | 80,339 | **NO** |
| compliant | 61,649 | 61,667 | **NO** |
| expected | 250,850 | 250,857 | **NO** |
| actual | 501,116 | 501,176 | **NO** |
| timely | 396,849 | 396,908 | **NO** |
| site_category_groups | 32 | 32 | yes |

Visits compared: 80320. Only in engine: 0. Only in reference: 19.
Site+Category rows with any difference: 7.

| Visit-level field | Mismatching visits |
|---|---:|
| site | 0 |
| category | 0 |
| interval_hours | 0 |
| expected | 0 |
| actual | 0 |
| timely | 0 |
| missing_late | 0 |
| status | 0 |
| los_hours | 0 |
| adm_no | 0 |
| ward_exact_vs_reference_display | 1257 |
| ward_case_insensitive | 15 |

## Notes

* Under the production policy every calculation field (expected, actual, timely, missing/late, status, LOS, site, category) and every site total matches the reference.
* `ward_exact_vs_reference_display`: the reference printed the critical ward in lower case for mixed-ward visits; this application deliberately shows the exact source value (see `docs/CMC_VISITNO_INVESTIGATION.md` and the methodology). Category is identical for every visit.
* The 19 eligible visits whose VisitNo is the text `CMC` are retained, exactly as in the benchmark; only the 'exclude' alternative removes them.
