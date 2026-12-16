# Monitor agent (Windows)

Runs on each company laptop. Collects activity and screenshots **only while the server says `WORKING`**, and locks the laptop after a long closed gap until an admin approves. Design: [../docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md) §3.1, §4, §5.2.

| Project | Runs as | Does |
|---|---|---|
| `src/Monitor.Service` | Windows service `MonitorAgent` (LocalSystem) | Enrollment, WebSocket + heartbeat, offline queue (SQLite), uploads, gap detection (boot / sleep / lid), starts and restarts the tray app |
| `src/Monitor.Tray` | The signed-in user's session | Foreground window and idle sampling, screenshots, lid events, tray icon, full-screen lock window |
| `src/Monitor.NativeHost` | Started by Chrome/Edge | Forwards website activity from the browser extension to the service |
| `src/Monitor.Core` | library | API client, config model, SQLite store, DPAPI token store, pipe protocol, span merging, lock rules |
| `tests/Monitor.Tests` | xUnit | 35 tests |

Nothing is configured on the laptop except the server URL and the enrollment token. Every behaviour (intervals, idle time, lock threshold, reasons, message, on/off) comes from `backend/config/monitoring.yaml` and changes live.

## Build

Needs the .NET 10 SDK or newer.

```powershell
cd agent-windows
dotnet test MonitorAgent.slnx
powershell -ExecutionPolicy Bypass -File install\build.ps1    # -> dist\MonitorAgent (self-contained, ~115 MB)
```

## Install on a laptop

1. Dashboard / `POST /api/admin/enroll-tokens {"crm_employee_id": "EMP-1"}` → one-time token (valid 72 h).
2. Copy `dist\MonitorAgent` to the laptop (or a network share) and run **as Administrator**:

```powershell
powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "https://mon.example.com" -EnrollToken "<token>"
```

The script installs to `C:\Program Files\MonitorAgent`, writes `C:\ProgramData\MonitorAgent\agent.json` (SYSTEM/Administrators only), and registers the service. The service is set to restart on failure, and standard users can't stop it. Upgrade: run the same command; the token is only needed for a new laptop. Remove: `uninstall.ps1`.

Works from Intune / GPO startup scripts / any RMM tool, since it's a single silent command per laptop.

## What happens on the laptop

| Server state | Tray icon | Activity / screenshots | Lock window |
|---|---|---|---|
| `WORKING` | green "Monitoring" | yes | no |
| `BREAK` | yellow "On break" | no | no |
| `OFF_DUTY` | grey "Off duty" | no | no |
| `LOCKED` | red "Locked" | no | yes |

**Lock flow**
1. The laptop was closed, asleep or off for longer than `lock.threshold_min`. Detected from the persisted last-alive time at boot, clock jumps after sleep, or lid close/open.
2. If it was `WORKING` when closed, the lock window appears at once with "Checking with the server…". This also works with no network; a Wi-Fi button is shown.
3. The gap is reported to the server, which subtracts breaks and off-duty time:
   - If the server answers "no lock" (for example, the gap was lunch), the window disappears.
   - If it answers "lock", the employee picks a reason and sends a request.
4. An admin approves in the dashboard or CRM, and the window disappears within about a second. If the admin rejects, the comment is shown and the employee can send a new request.
5. `lock.idle_lock_min` without mouse or keyboard locks the same way, at once. With `lock.idle_lock_always` this also happens on breaks and off duty. Waking from sleep starts a fresh count, and only the Windows user at the screen counts.
6. The lock state is saved locally. A reboot or sign-out keeps it locked, and starting a break never unlocks it.

## Files on the laptop

| Path | Contents |
|---|---|
| `C:\Program Files\MonitorAgent\` | Program files |
| `C:\ProgramData\MonitorAgent\agent.json` | `server_url`, one-time `enroll_token` (removed after enrollment) |
| `C:\ProgramData\MonitorAgent\device.token` | Device token, DPAPI-encrypted |
| `C:\ProgramData\MonitorAgent\agent.db` | Upload queue + cached state/config |
| `C:\ProgramData\MonitorAgent\logs\` | Service logs (14 days) |
| `%LocalAppData%\MonitorAgent\logs\` | Tray logs |

## Development without installing

Runs the service as a normal console app against a local backend. The service reads `MONITOR_AGENT_DATA\agent.json`.

```powershell
$env:MONITOR_AGENT_DATA = "$PWD\.devdata"; $env:MONITOR_AGENT_DEV = "1"   # dev: skip pipe caller check (Debug builds only)
dotnet run --project src\Monitor.Service
dotnet run --project src\Monitor.Tray      # in another terminal; takes real screenshots of your screen
```

To test the lock window without waiting 20 minutes, stop the service, set `last_alive` in `agent.db` (table `kv`) to 30 minutes ago with `state_at_alive = WORKING`, and start it again. The backend must see the employee as punched in during that time.

## Limits (v1)

- **Ctrl+Alt+Del** can't be blocked by any app. Task Manager should be disabled by GPO (`DisableTaskMgr`), and the lock window comes back at every sign-in while locked. A Credential Provider (v2) would close this gap completely.
- **Local administrators** can stop the service. Employees must be standard users.
- **Code signing:** sign the three `.exe` files before rollout to avoid SmartScreen and antivirus warnings.
