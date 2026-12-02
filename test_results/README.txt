Engine 2.1.0 results (this delivery), Linux / Python 3.12, SYNTHETIC data only:
  unit_test_run_v2_1.txt  - full suite verbose: 213 tests OK (2 skipped: gated October regression + gated launch test)
  smoke_http_linux.txt    - live app (upload, preflight, generate, download, cancel, exit, orphan check, staging deleted): ALL PASSED
Scale (synthetic): 150,000 rows x 20 columns with machine fields: ~32 s end to end, peak ~200 MB, output verified.
NOT run: real November / Aug-Oct data, October regression, Windows exe, Microsoft Excel.
