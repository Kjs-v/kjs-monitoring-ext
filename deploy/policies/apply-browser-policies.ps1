# Chrome + Edge machine policies for monitored laptops. Run as Administrator (install.ps1 -BrowserPolicies calls it).
#   powershell -ExecutionPolicy Bypass -File apply-browser-policies.ps1 -ExtensionId <32-char id> [-BlockDevTools] [-Remove]
#
# - Incognito / InPrivate, guest mode and new profiles disabled (no untracked browsing)
# - Monitoring extension force-installed (users cannot disable or remove it)
# - Only machine-level native-messaging hosts allowed (users cannot register a fake "com.company.monitor")
# - Developer tools blocked for the forced extension; -BlockDevTools blocks them everywhere
# Check the result in the browser at chrome://policy and edge://policy.
param(
    [string]$ExtensionId,
    # Chrome Web Store (works on any Windows PC). A self-hosted update.xml only works on domain-joined / managed PCs.
    [string]$UpdateUrl = "https://clients2.google.com/service/update2/crx",
    [switch]$BlockDevTools,
    [switch]$Remove
)
$ErrorActionPreference = "Stop"
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    throw "Run this script as Administrator."
}
if (-not $Remove -and $ExtensionId -notmatch '^[a-p]{32}$') { throw "-ExtensionId must be the 32-letter extension id." }

$browsers = @(
    @{ Key = "HKLM:\SOFTWARE\Policies\Google\Chrome"; Private = "IncognitoModeAvailability"; AddProfile = "BrowserAddPersonEnabled" },
    @{ Key = "HKLM:\SOFTWARE\Policies\Microsoft\Edge"; Private = "InPrivateModeAvailability"; AddProfile = "BrowserAddProfileEnabled" }
)
$slot = "9001"   # our entry in ExtensionInstallForcelist (leaves other entries alone)

foreach ($b in $browsers) {
    $key = $b.Key
    $force = Join-Path $key "ExtensionInstallForcelist"
    if ($Remove) {
        foreach ($n in $b.Private, "BrowserGuestModeEnabled", $b.AddProfile, "NativeMessagingUserLevelHosts", "DeveloperToolsAvailability") {
            Remove-ItemProperty -Path $key -Name $n -ErrorAction SilentlyContinue
        }
        Remove-ItemProperty -Path $force -Name $slot -ErrorAction SilentlyContinue
        continue
    }
    # Create the keys only if missing: New-Item -Force on an existing key wipes the policies already in it
    foreach ($k in $key, $force) { if (-not (Test-Path $k)) { New-Item -Force $k | Out-Null } }
    Set-ItemProperty $key $b.Private 1 -Type DWord                 # 1 = private browsing disabled
    Set-ItemProperty $key "BrowserGuestModeEnabled" 0 -Type DWord
    Set-ItemProperty $key $b.AddProfile 0 -Type DWord
    Set-ItemProperty $key "NativeMessagingUserLevelHosts" 0 -Type DWord
    Set-ItemProperty $key "DeveloperToolsAvailability" ($(if ($BlockDevTools) { 2 } else { 0 })) -Type DWord
    Set-ItemProperty $force $slot "$ExtensionId;$UpdateUrl" -Type String
}
Write-Host ($(if ($Remove) { "Browser policies removed." } else { "Browser policies applied. Restart Chrome/Edge, then check chrome://policy and edge://policy." }))
