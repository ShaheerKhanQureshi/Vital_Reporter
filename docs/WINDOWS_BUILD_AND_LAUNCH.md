# Windows Build, Test and Launch Instructions

> **Status: the Windows executable has NOT been built or tested by the author.** No Windows machine, PyInstaller or Microsoft Excel was available in the development environment. The scripts below are provided so that the build and the checks can be run on a real Windows machine (or GitHub Actions `windows-latest`) – until they pass there, Windows compatibility must not be assumed.

## Requirements
Windows 10/11 x64, Python 3.12 x64 (build machine only), the project folder. The *user* machine needs nothing installed.

## Build (one-folder, recommended)
```
powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
```
The script creates `.venv-build`, installs `requirements.txt`, **runs the whole test suite (aborts on failure)**, runs PyInstaller (`pyinstaller.spec`, `console=False`), then `scripts\verify_build.ps1`.
Output: `dist\ChildLifeVitalCompliance\ChildLifeVitalCompliance.exe` (distribute the whole folder). Optional single file: add `-OneFile` (slower start-up; test before use).

### Offline / reproducible dependencies
On a machine with internet: `powershell -File scripts\make_wheelhouse.ps1` (downloads pinned wheels to `wheelhouse\`). On the offline build machine: `scripts\build_windows.ps1 -Offline`.
The pins in `requirements.txt` (notably PyInstaller 6.11.1) were not installed in the author's environment: if pip cannot resolve a pin, use the nearest available version and re-run the tests.

### No local Windows machine?
Push the project to a GitHub repository and run the **windows-build** workflow (`.github/workflows/windows-build.yml`): it runs the tests, builds the exe, runs `verify_build.ps1` and uploads the folder as an artifact.

## What `verify_build.ps1` checks
It starts the exe hidden (fails if the process owns a visible window) and runs `scripts\smoke_http.py` against it: GUI + static assets served from 127.0.0.1; API refused without the session token, cross-origin and non-JSON POSTs refused; upload; validation; background generation with progress; second job refused; download of the verified workbook; **cancellation of a running worker process** (no output, temp files removed); `/api/exit`; server stops; lock file removed; no orphan process; the default browser launch recorded as successful (`browser_opened` in `instance.json`). The same script passes against the source build on Linux (`scripts/run_smoke_linux.sh`). *History:* the previous PowerShell smoke test failed because its exit request had no JSON content type/body (the server correctly answered 415); that is fixed by using the shared script.

## Manual acceptance test (must be done on Windows)
1. Double-click `ChildLifeVitalCompliance.exe`: **no command window**, the default browser opens the GUI.
2. Select the October workbook, month October / year 2026, click *Generate Reports*; the page stays responsive and shows progress; *Cancel* works.
3. Result must read **Partially completed** (set data unavailable) with 80,339 eligible visits, 61,667 compliant.
4. Download the workbook and run `scripts\excel_verify.ps1 -Report <file> -Source <VITALS_DATA_OCT.xlsx>` on a PC with desktop Excel; review the exported PDF and open the workbook by hand (formatting, charts, filter, formulas, methodology, raw sheets).
5. Click *Exit Application*; confirm in Task Manager that no `ChildLifeVitalCompliance.exe` remains. Also test: closing the tab only (the process ends after ~15 minutes idle), starting the exe twice (second start just opens the running instance).
6. Unsigned exe: SmartScreen warning expected; sign with an organisational certificate (`signtool sign /fd SHA256 /tr <timestamp-url> /td SHA256 /a ChildLifeVitalCompliance.exe`) for deployment.

## Run from source (any OS with Python 3.12)
```
pip install -r requirements.txt
python run_app.py
python -m unittest discover -s tests -t .
```
