# Installs / upgrades the Monitor agent. Run as Administrator from the built folder (dist\MonitorAgent):
#   powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl https://mon.example.com -EnrollToken <token>
# The enrollment token comes from the dashboard / POST /api/admin/enroll-tokens (one per laptop, single use).
# On upgrade, -EnrollToken can be left out: the laptop keeps its device token.
param(
    [Parameter(Mandatory = $true)][string]$ServerUrl,
    [string]$EnrollToken,
    [string]$InstallDir = "$env:ProgramFiles\MonitorAgent",
    [string]$ExtensionId = "",  # browser extension id; registers the native host for Chrome + Edge
    [switch]$BrowserPolicies,   # also apply browser policies (needs -ExtensionId): no incognito, force-install extension
    [switch]$BlockDevTools      # with -BrowserPolicies: block browser developer tools everywhere
)
$ErrorActionPreference = "Stop"
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this script as Administrator."
}
$service = "MonitorAgent"
$src = $PSScriptRoot
$data = Join-Path $env:ProgramData "MonitorAgent"

# 1. stop old version
if (Get-Service $service -ErrorAction SilentlyContinue) {
    Stop-Service $service -Force -ErrorAction SilentlyContinue
    Get-Process Monitor.Tray, Monitor.NativeHost -ErrorAction SilentlyContinue | Stop-Process -Force
}

# 2. files
New-Item -ItemType Directory -Force $InstallDir | Out-Null
Copy-Item (Join-Path $src "*") $InstallDir -Recurse -Force -Exclude "install.ps1"

# 3. data folder: SYSTEM + Administrators only (device token, queue, cached state)
New-Item -ItemType Directory -Force $data | Out-Null
icacls $data /inheritance:r /grant:r "*S-1-5-18:(OI)(CI)F" "*S-1-5-32-544:(OI)(CI)F" | Out-Null
$settingsFile = Join-Path $data "agent.json"
$settings = @{ server_url = $ServerUrl.TrimEnd("/") }
if ($EnrollToken) { $settings.enroll_token = $EnrollToken }
elseif (Test-Path $settingsFile) {
    $old = Get-Content $settingsFile -Raw | ConvertFrom-Json
    if ($old.enroll_token) { $settings.enroll_token = $old.enroll_token }
}
[IO.File]::WriteAllText($settingsFile, ($settings | ConvertTo-Json -Compress), (New-Object Text.UTF8Encoding($false)))

# 4. service: automatic (delayed), restart on every failure, users cannot stop it
$exe = Join-Path $InstallDir "Monitor.Service.exe"
if (-not (Get-Service $service -ErrorAction SilentlyContinue)) {
    sc.exe create $service binPath= "`"$exe`"" start= delayed-auto DisplayName= "Monitor Agent" | Out-Null
} else {
    sc.exe config $service binPath= "`"$exe`"" start= delayed-auto | Out-Null
}
sc.exe description $service "Company laptop monitoring agent (working time only)." | Out-Null
sc.exe failure $service reset= 86400 actions= restart/5000/restart/5000/restart/30000 | Out-Null
sc.exe failureflag $service 1 | Out-Null
# start/stop/config only for SYSTEM and Administrators; interactive users can only query
sc.exe sdset $service "D:(A;;CCLCSWRPWPDTLOCRRC;;;SY)(A;;CCDCLCSWRPWPDTLOCRSDRCWDWO;;;BA)(A;;CCLCSWLOCRRC;;;IU)" | Out-Null

# 5. browser native-messaging host (Chrome + Edge), used by the extension
if ($ExtensionId) {
    $manifest = Join-Path $InstallDir "com.company.monitor.json"
    @{
        name = "com.company.monitor"; description = "Monitor agent native host"; type = "stdio"
        path = (Join-Path $InstallDir "Monitor.NativeHost.exe")
        allowed_origins = @("chrome-extension://$ExtensionId/")
    } | ConvertTo-Json | Set-Content -Encoding utf8 $manifest
    foreach ($k in "HKLM:\SOFTWARE\Google\Chrome\NativeMessagingHosts\com.company.monitor",
                   "HKLM:\SOFTWARE\Microsoft\Edge\NativeMessagingHosts\com.company.monitor") {
        New-Item -Force $k | Out-Null
        Set-ItemProperty $k "(default)" $manifest
    }
}

if ($BrowserPolicies) {
    if (-not $ExtensionId) { throw "-BrowserPolicies needs -ExtensionId" }
    & (Join-Path $InstallDir "apply-browser-policies.ps1") -ExtensionId $ExtensionId -BlockDevTools:$BlockDevTools
}

Start-Service $service
Write-Host "Monitor agent installed in $InstallDir and started. Logs: $data\logs"
