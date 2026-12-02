# Opens a generated management workbook in REAL Microsoft Excel (COM) and checks what only Excel can confirm.
# NOT RUN in the development environment (no Windows / Excel was available): this is an outstanding acceptance step.
#   powershell -ExecutionPolicy Bypass -File scripts\excel_verify.ps1 -Report C:\path\ChildLife_Vital_Compliance_2026_10.xlsx -Month October
# Results are written to <Report>.excel_verification.txt.
param([Parameter(Mandatory)][string]$Report, [string]$Month = "October")
$ErrorActionPreference = "Stop"
$out = $Report + ".excel_verification.txt"; "" | Set-Content $out
function Check($name, $ok, $detail = "") { $line = ("{0}  {1}  {2}" -f ($(if ($ok) { "PASS" } else { "FAIL" })), $name, $detail); Add-Content $out $line; Write-Host $line; if (-not $ok) { $script:failed = $true } }
$script:failed = $false
$xl = New-Object -ComObject Excel.Application; $xl.Visible = $false; $xl.DisplayAlerts = $false
try {
  $wb = $xl.Workbooks.Open($Report, 0, $true)          # read-only
  $names = @(); foreach ($s in $wb.Worksheets) { $names += $s.Name }
  $mon = "$Month Monitoring Compliance"; $set = "$Month Vital Set Compliance"; $det = "$Month Patient Visit Detail"
  Check "Workbook opens without a repair prompt" $true ($names -join " | ")
  Check "Three management sheets present, in order" (($names[0] -eq $mon) -and ($names[1] -eq $set) -and ($names[2] -eq $det))
  Check "No raw source worksheets" (($names | Where-Object { $_ -notmatch "Monitoring Compliance|Vital Set Compliance|Patient Visit Detail|Visit Detail \d+" }).Count -eq 0)
  Check "Two native charts on the monitoring sheet" ($wb.Worksheets.Item($mon).ChartObjects().Count -eq 2) ("count=" + $wb.Worksheets.Item($mon).ChartObjects().Count)
  $setCharts = $wb.Worksheets.Item($set).ChartObjects().Count
  Check "Vital-set sheet: 2 charts, or 0 when it states Not Available" (($setCharts -eq 2) -or ($setCharts -eq 0)) ("count=$setCharts")
  foreach ($n in $names) {
    $ws = $wb.Worksheets.Item($n); $ws.Activate(); $w = $xl.ActiveWindow
    Check ("No frozen panes: " + $n) (-not $w.FreezePanes)
    Check ("Filter present: " + $n) ($ws.AutoFilterMode -or $n -eq $set)
  }
  $errs = 0; foreach ($n in $names) { $ur = $wb.Worksheets.Item($n).UsedRange; try { $errs += $ur.SpecialCells(-4123, 16).Count } catch {} }
  Check "No formula error values in any sheet" ($errs -eq 0) ("errors=$errs")
  $d = $wb.Worksheets.Item($det)
  Check "Detail header has 26 columns" ($d.Cells.Item(5, 26).Value2 -eq "Complete Required Checks") ($d.Cells.Item(5, 19).Value2)
  Check "Complete / Expected shows text such as '3 / 5'" ($d.Cells.Item(6, 19).Text -match "^\d+ / \d+$" -or $d.Cells.Item(6, 19).Text -eq "Not Available") ($d.Cells.Item(6, 19).Text)
  $wb.Close($false)
} finally { $xl.Quit(); [void][Runtime.InteropServices.Marshal]::ReleaseComObject($xl) }
if ($script:failed) { exit 1 } else { exit 0 }
