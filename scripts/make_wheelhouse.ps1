# Run ONCE on a machine with internet to create an offline wheelhouse; then build/install with -Offline.
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
py -3.12 -m pip download -r requirements.txt -d wheelhouse
Write-Host "Wheelhouse created in .\wheelhouse (copy it with the project to the offline build machine)."
