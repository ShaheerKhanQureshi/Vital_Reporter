# Build the distributable Windows application (run on a Windows machine with Python 3.12 x64).
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1            # one-folder (recommended)
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1 -OneFile   # optional single exe
param([switch]$OneFile, [switch]$Offline)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path .venv-build)) { py -3.12 -m venv .venv-build }
$py = ".\.venv-build\Scripts\python"
if ($Offline) {
  # reproducible offline install from the wheelhouse created by scripts\make_wheelhouse.ps1
  & $py -m pip install --no-index --find-links wheelhouse -r requirements.txt
} else {
  & $py -m pip install --upgrade pip
  & $py -m pip install -r requirements.txt
}
& $py -m unittest discover -s tests -t .            # never package a build whose tests fail
if ($LASTEXITCODE -ne 0) { throw "Tests failed - build aborted." }
if ($OneFile) { $env:CLVCR_ONEFILE = "1" } else { Remove-Item Env:CLVCR_ONEFILE -ErrorAction SilentlyContinue }
Remove-Item -Recurse -Force build, dist -ErrorAction SilentlyContinue
& $py -m PyInstaller --noconfirm pyinstaller.spec
if ($LASTEXITCODE -ne 0) { throw "PyInstaller failed." }
powershell -ExecutionPolicy Bypass -File scripts\verify_build.ps1 -OneFile:$OneFile
Write-Host "Build finished. The executable is NOT code-signed unless you sign it (see docs/TECHNICAL_DOCUMENTATION.md)."
