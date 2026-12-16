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

# HTTPS only; plain HTTP only to this machine (development). The agent refuses anything else too.
$uri = $null
if (-not [Uri]::TryCreate($ServerUrl, [UriKind]::Absolute, [ref]$uri) -or
    -not ($uri.Scheme -eq "https" -or ($uri.Scheme -eq "http" -and $uri.IsLoopback))) {
    throw "-ServerUrl must be https://... (http:// only for localhost)."
}

# A folder only SYSTEM and Administrators control. A folder that is itself a link (junction/symlink) or a file is moved
# aside and made again. In a real folder, each file is checked instead of the whole folder: the owners are read first,
# then owner and rights are reset (no normal user can write here any more), and only what a normal user made is taken
# out. What the service wrote (device token, queue, lock state, logs) is owned by SYSTEM/Administrators and stays, so an
# upgrade never has to enroll the laptop again. SIDs, not names: S-1-5-18 SYSTEM, S-1-5-32-544 Administrators,
# S-1-5-32-545 Users, S-1-5-80-9560... TrustedInstaller.
$TrustedOwners = @(
    "S-1-5-18", "S-1-5-32-544", "S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464",
    [Security.Principal.WindowsIdentity]::GetCurrent().User.Value   # the administrator running this installer
)
$AdminCache = @{}

# A direct member of the local Administrators group (an older installer left files owned by the admin who ran it).
function Test-LocalAdmin([string]$Sid) {
    if ($AdminCache.ContainsKey($Sid)) { return $AdminCache[$Sid] }
    $found = $false
    try {
        $group = [ADSI]"WinNT://./$((New-Object Security.Principal.SecurityIdentifier "S-1-5-32-544").Translate([Security.Principal.NTAccount]).Value.Split('\')[-1]),group"
        foreach ($m in $group.Invoke("Members")) {
            $bytes = $m.GetType().InvokeMember("objectSid", "GetProperty", $null, $m, $null)
            if ((New-Object Security.Principal.SecurityIdentifier($bytes, 0)).Value -eq $Sid) { $found = $true; break }
        }
    } catch { Write-Warning "Could not read the Administrators group: $_" }
    $AdminCache[$Sid] = $found
    return $found
}

function Test-TrustedOwner([string]$Sid) {
    return [bool]$Sid -and (($Sid -in $TrustedOwners) -or (Test-LocalAdmin $Sid))
}

# Every entry under $Dir (links are not followed) with its owner SID; $null when it can't be read.
function Get-OwnerMap([string]$Dir) {
    $map = @{}
    $todo = New-Object Collections.Generic.Stack[string]
    $todo.Push($Dir)
    while ($todo.Count) {
        foreach ($e in [IO.Directory]::EnumerateFileSystemEntries($todo.Pop())) {
            $attr = [IO.File]::GetAttributes($e)
            if ($attr -band [IO.FileAttributes]::ReparsePoint) { $map[$e] = $null; continue }
            try { $map[$e] = (Get-Acl -LiteralPath $e).GetOwner([Security.Principal.SecurityIdentifier]).Value }
            catch { $map[$e] = $null }
            if ($attr -band [IO.FileAttributes]::Directory) { $todo.Push($e) }
        }
    }
    return $map
}

# Takes out of $Dir every entry not in $Before with a trusted owner (also anything that appeared after $Before was
# read). Moved under $Aside (made only if needed), or deleted with -Delete. Returns how many were taken out.
function Remove-UntrustedEntries([string]$Dir, [hashtable]$Before, [string]$Aside, [switch]$Delete) {
    $n = 0
    $entries = [IO.Directory]::EnumerateFileSystemEntries($Dir, "*", [IO.SearchOption]::AllDirectories) |
        Sort-Object Length   # a folder before what is inside it
    foreach ($e in $entries) {
        if (-not (Test-Path -LiteralPath $e)) { continue }   # inside a folder already taken out
        if (Test-TrustedOwner $Before[$e]) { continue }
        $n++
        if ($Delete) { Remove-Item -LiteralPath $e -Recurse -Force; continue }
        $to = Join-Path $Aside $e.Substring($Dir.Length).TrimStart("\")
        New-Item -ItemType Directory -Force (Split-Path -Parent $to) | Out-Null
        Move-Item -LiteralPath $e -Destination $to
    }
    return $n
}

# -DeleteUntrusted: delete what a normal user made instead of keeping it aside (the program folder: the copy that
# follows replaces every program file anyway).
function Set-SecureDir([string]$Path, [string[]]$Grants, [switch]$DeleteUntrusted) {
    $Path = [IO.Path]::GetFullPath($Path).TrimEnd("\")
    $stamp = Get-Date -Format yyyyMMddHHmmss
    $before = $null
    if (Test-Path -LiteralPath $Path) {
        $item = Get-Item -LiteralPath $Path -Force
        $why = $null
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { $why = "it is a link" }
        elseif (-not $item.PSIsContainer) { $why = "it is a file" }
        if ($why) {
            $aside = "$(Split-Path -Leaf $Path).untrusted-$stamp"
            Write-Warning "$Path moved aside to $aside because $why."
            Rename-Item -LiteralPath $Path -NewName $aside   # renames the link itself, never its target
        } else {
            $before = Get-OwnerMap $Path   # read before the owners are reset below
        }
    }
    New-Item -ItemType Directory -Force $Path | Out-Null
    Remove-ReparsePoints $Path
    takeown /F $Path /R /A /D Y | Out-Null
    if ($LASTEXITCODE -ne 0) { Write-Warning "takeown on $Path failed ($LASTEXITCODE); setting the owner with icacls" }
    icacls $Path /setowner "*S-1-5-32-544" /T /C /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /setowner on $Path failed ($LASTEXITCODE)" }
    icacls $Path /reset /T /C /Q | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /reset on $Path failed ($LASTEXITCODE)" }
    icacls $Path /inheritance:r /grant:r @Grants | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "icacls /grant on $Path failed ($LASTEXITCODE)" }
    if ($null -ne $before) {
        # Only SYSTEM and Administrators can write here now: take out what a normal user had made.
        $aside = "$Path.untrusted-$stamp"
        $n = Remove-UntrustedEntries $Path $before $aside -Delete:$DeleteUntrusted
        if ($n -and $DeleteUntrusted) { Write-Warning "${n} file(s) in $Path made by a normal user were deleted." }
        elseif ($n) { Write-Warning "${n} file(s) in $Path made by a normal user were moved to $aside." }
    }
}

# Links inside the folder would let takeown/icacls /T change a folder elsewhere: delete the links (not their targets).
function Remove-ReparsePoints([string]$Dir) {
    foreach ($e in [IO.Directory]::EnumerateFileSystemEntries($Dir)) {
        $attr = [IO.File]::GetAttributes($e)
        if ($attr -band [IO.FileAttributes]::ReparsePoint) {
            Write-Warning "Removing link $e"
            if ($attr -band [IO.FileAttributes]::Directory) { [IO.Directory]::Delete($e, $false) } else { [IO.File]::Delete($e) }
        } elseif ($attr -band [IO.FileAttributes]::Directory) {
            Remove-ReparsePoints $e
        }
    }
}

# 1. stop old version
if (Get-Service $service -ErrorAction SilentlyContinue) {
    Stop-Service $service -Force -ErrorAction SilentlyContinue
    Get-Process Monitor.Tray, Monitor.NativeHost -ErrorAction SilentlyContinue | Stop-Process -Force
}

# 2. files: SYSTEM + Administrators full control, Users read and run
Set-SecureDir $InstallDir @("*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F", "*S-1-5-32-545:(OI)(CI)RX") -DeleteUntrusted
Copy-Item (Join-Path $src "*") $InstallDir -Recurse -Force -Exclude "install.ps1"

# 3. data folder: SYSTEM + Administrators only (device token, queue, cached state)
Set-SecureDir $data @("*S-1-5-18:(OI)(CI)F", "*S-1-5-32-544:(OI)(CI)F")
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
    # Only machine-level hosts: otherwise a user can register their own "com.company.monitor" in HKCU and receive
    # the extension's messages. Note: this also blocks other per-user hosts (e.g. password-manager helpers).
    foreach ($p in "HKLM:\SOFTWARE\Policies\Google\Chrome", "HKLM:\SOFTWARE\Policies\Microsoft\Edge") {
        if (-not (Test-Path $p)) { New-Item -Path $p -Force | Out-Null }   # never -Force on an existing key: it clears it
        New-ItemProperty -Path $p -Name "NativeMessagingUserLevelHosts" -PropertyType DWord -Value 0 -Force | Out-Null
    }
}

if ($BrowserPolicies) {
    if (-not $ExtensionId) { throw "-BrowserPolicies needs -ExtensionId" }
    & (Join-Path $InstallDir "apply-browser-policies.ps1") -ExtensionId $ExtensionId -BlockDevTools:$BlockDevTools
}

Start-Service $service
Write-Host "Monitor agent installed in $InstallDir and started. Logs: $data\logs"
