# Smoke-test the PACKAGED executable on Windows. Not run by the author (no Windows available) - run it on Windows.
# Starts the exe hidden, then runs scripts\smoke_http.py (the same checks that pass against the source build on Linux):
# GUI served, token / Origin / JSON-content-type protections, upload, validation, background generation, download,
# cancellation of a running worker process, clean shutdown, no orphan process. Also checks there is no console window.
param([switch]$OneFile, [string]$Python = "")
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not $Python) { $Python = if (Test-Path ".\.venv-build\Scripts\python.exe") { ".\.venv-build\Scripts\python.exe" } else { "python" } }
$exe = if ($OneFile) { "dist\ChildLifeVitalCompliance.exe" } else { "dist\ChildLifeVitalCompliance\ChildLifeVitalCompliance.exe" }
if (-not (Test-Path $exe)) { throw "Executable not found: $exe" }
$env:CLVCR_DATA_DIR = Join-Path $env:TEMP ("clvcr_verify_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Force $env:CLVCR_DATA_DIR | Out-Null
$p = Start-Process $exe -PassThru -WindowStyle Hidden
try {
  Start-Sleep -Seconds 3
  if ($p.HasExited) { throw "The executable exited immediately." }
  $p.Refresh()
  if ($p.MainWindowHandle -ne 0) { throw "The executable owns a visible window (a console must not appear)." }
  & $Python scripts\smoke_http.py --data-dir $env:CLVCR_DATA_DIR --require-browser --pid $p.Id
  if ($LASTEXITCODE -ne 0) { throw "smoke_http.py reported failures." }
  $p.WaitForExit(15000) | Out-Null
  if (-not $p.HasExited) { throw "Process still running after /api/exit (orphan)." }
  $left = Get-Process -Name "ChildLifeVitalCompliance" -ErrorAction SilentlyContinue
  if ($left) { throw "Orphan ChildLifeVitalCompliance process(es) remain." }
  Write-Host "verify_build: ALL CHECKS PASSED"
} finally {
  if (-not $p.HasExited) { Stop-Process -Id $p.Id -Force }
}
