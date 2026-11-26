# Builds a self-contained release of the agent into agent-windows\dist\MonitorAgent (no .NET needed on laptops).
#   powershell -ExecutionPolicy Bypass -File install\build.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$out = Join-Path $root "dist\MonitorAgent"
if (Test-Path $out) { Remove-Item -Recurse -Force $out }

dotnet test (Join-Path $root "MonitorAgent.slnx") -c Release
if ($LASTEXITCODE -ne 0) { throw "tests failed" }

foreach ($p in "Monitor.Service", "Monitor.Tray", "Monitor.NativeHost") {
    dotnet publish (Join-Path $root "src\$p\$p.csproj") -c Release -r win-x64 --self-contained true -o $out -p:DebugType=none
    if ($LASTEXITCODE -ne 0) { throw "publish $p failed" }
}
Copy-Item (Join-Path $PSScriptRoot "install.ps1"), (Join-Path $PSScriptRoot "uninstall.ps1") $out
Copy-Item (Join-Path $root "..\deploy\policies\apply-browser-policies.ps1") $out
Write-Host "Built $out"
