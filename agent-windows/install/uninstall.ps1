# Removes the Monitor agent. Run as Administrator. -KeepData keeps %ProgramData%\MonitorAgent (token, queue).
param([string]$InstallDir = "$env:ProgramFiles\MonitorAgent", [switch]$KeepData)
$ErrorActionPreference = "Stop"
$service = "MonitorAgent"
if (Get-Service $service -ErrorAction SilentlyContinue) {
    Stop-Service $service -Force -ErrorAction SilentlyContinue
    sc.exe delete $service | Out-Null
}
Get-Process Monitor.Tray, Monitor.NativeHost -ErrorAction SilentlyContinue | Stop-Process -Force
foreach ($k in "HKLM:\SOFTWARE\Google\Chrome\NativeMessagingHosts\com.company.monitor",
               "HKLM:\SOFTWARE\Microsoft\Edge\NativeMessagingHosts\com.company.monitor") {
    if (Test-Path $k) { Remove-Item -Recurse -Force $k }
}
foreach ($p in "HKLM:\SOFTWARE\Policies\Google\Chrome", "HKLM:\SOFTWARE\Policies\Microsoft\Edge") {
    Remove-ItemProperty -Path $p -Name "NativeMessagingUserLevelHosts" -ErrorAction SilentlyContinue
}
$policies = Join-Path $InstallDir "apply-browser-policies.ps1"
if (Test-Path $policies) { & $policies -Remove }
Set-Location $env:TEMP
if (Test-Path $InstallDir) { Remove-Item -Recurse -Force $InstallDir }
if (-not $KeepData) { Remove-Item -Recurse -Force (Join-Path $env:ProgramData "MonitorAgent") -ErrorAction SilentlyContinue }
Write-Host "Monitor agent removed."
