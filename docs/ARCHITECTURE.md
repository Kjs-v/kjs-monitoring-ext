# System Architecture — Employee Monitoring System

> Status: v1.1, 2026-11-26 — backend built (see `backend/`)
> Stack: **Windows agent (C# .NET 10 LTS)** · **Browser extension (MV3)** · **FastAPI + PostgreSQL + Redis + scheduler process** · **React dashboard** · **KVM 2 VPS**
> All behaviour settings live in one file: **`backend/config/monitoring.yaml`** (see §10)
> Scale target: **200 employees / 200 laptops**

---

## 1. Summary

The company CRM is the **source of truth for attendance** (punch in, punch out, breaks).
The monitoring system decides **how working time is spent** and enforces the **auto-lock rule**.

- Monitoring runs **only during working time** = punched in on the CRM **and** not on a break.
- Screenshot every **10 minutes** (all monitors), app/window tracking, website tracking, idle detection.
- Incognito / InPrivate / Guest mode **disabled by browser policy**.
- Laptop closed / asleep / off for **more than 20 minutes of working time** → **locks on reopen** → **admin approval only** (dashboard or CRM). No offline/OTP unlock.
- Employee monitoring consent is already collected by the company.
- CRM is **polled every 30 seconds** (CRM cannot send webhooks).
- CRM pages **read reports, live status and approvals** from the monitoring API.

Explicitly **not** collected: keystrokes, passwords, webcam, microphone, page content, form input.

---

## 2. High-level architecture

```
                         ┌──────────────────────────────────────────────┐
                         │            COMPANY CRM (existing)            │
                         │  Attendance (punch/break) · Approvals · Reports│
                         └───────────────┬───────────────▲──────────────┘
              polled every 30 s          │               │  CRM pages call monitoring API
              (attendance changes,       │               │  (reports, live status, alerts,
               employees, managers)      │               │   unlock decisions, SSO)
                                         ▼               │
┌───────────────────────────────────────────────────────────────────────────────────────┐
│                         MONITORING SERVER  (KVM 2 VPS, Docker Compose)                 │
│                                                                                       │
│   ┌──────────┐   ┌───────────────────────────┐   ┌────────────────┐  ┌─────────────┐  │
│   │  Nginx   │──▶│  FastAPI (Uvicorn x4)     │──▶│  PostgreSQL 16 │  │   Redis     │  │
│   │  HTTPS   │   │  REST + WebSocket hub     │   └────────────────┘  │ broker/pub- │  │
│   │  React   │   │  lock engine, auth, SSO   │◀─────────────────────▶│ sub/cache   │  │
│   │  build   │   └───────────────────────────┘                       └──────┬──────┘  │
│   └──────────┘                │                                             │         │
│                               ▼                                             ▼         │
│                ┌───────────────────────────┐          ┌──────────────────────────┐    │
│                │ /data/screenshots (AES-GCM│          │ Scheduler process        │    │
│                │ encrypted, 15-day delete) │          │ CRM poll, summaries,     │    │
│                └───────────────────────────┘          │ retention, offline alerts│    │
│   config/monitoring.yaml ── watched by API + scheduler, changes pushed to laptops     │
│                                                       └──────────────────────────┘    │
└───────────────────────────────────────────▲───────────────────────────────────────────┘
                     HTTPS: events,         │          WebSocket: state changes,
                     screenshots, heartbeat │          unlock decisions, config
                                            │
┌───────────────────────────────────────────┴───────────────────────────────────────────┐
│                               EMPLOYEE LAPTOP (Windows 10/11)                          │
│                                                                                       │
│   ┌──────────────────────────┐   named pipe   ┌──────────────────────────────────┐    │
│   │ Monitor.Service          │◀──────────────▶│ Monitor.Tray (user session)      │    │
│   │ Windows service, SYSTEM  │                │ screenshots, active window, idle,│    │
│   │ watchdog, sync, WS conn, │                │ lock screen, tray icon           │    │
│   │ power events, SQLite     │                └──────────────────────────────────┘    │
│   └──────────────────────────┘                                ▲                       │
│                                                               │ native messaging      │
│                                               ┌───────────────┴──────────────────┐    │
│                                               │ Browser extension (Chrome, Edge) │    │
│                                               │ domain, title, time per site     │    │
│                                               └──────────────────────────────────┘    │
└───────────────────────────────────────────────────────────────────────────────────────┘
```

**Rule:** the laptop never talks to the CRM. All CRM traffic goes through the backend.

---

## 3. Components

### 3.1 Windows agent (`agent-windows/`)

| Project | Type | Runs as | Responsibility |
|---|---|---|---|
| `Monitor.Core` | .NET 10 class library | — | Shared models, API client, SQLite cache, config, logging |
| `Monitor.Service` | .NET 10 Worker Service | Windows service (LocalSystem), auto-start, restart on failure | Watchdog for tray app, WebSocket connection, upload queue, power/session events, state machine, heartbeat |
| `Monitor.Tray` | .NET 10 WinForms | User session, started by service via `CreateProcessAsUser` | Screenshots, foreground window, idle time, lock screen overlay, tray icon |
| `Monitor.NativeHost` | .NET 10 console | Started by browser | Native-messaging host that receives extension events and forwards to service |
| `install/` | PowerShell (`build.ps1`, `install.ps1`, `uninstall.ps1`) | — | Self-contained build, silent install, service registration + recovery, enrollment token, native-host registry keys. An MSI wrapper can be added later for Intune/GPO. |

**Why two processes:** Windows services run in session 0 and cannot capture the user's screen. The tray app runs in the user session; the service restarts it within 5 s if it is killed.

**Key Win32 / .NET APIs**

| Need | API |
|---|---|
| Screenshot (all monitors) | `Screen.AllScreens` + `Graphics.CopyFromScreen` → JPEG (`screenshot_quality`, downscaled to `screenshot_max_width`); server re-encodes to WebP |
| Active window | `GetForegroundWindow`, `GetWindowText`, `GetWindowThreadProcessId` → process name |
| Idle time | `GetLastInputInfo` (timestamp only — no key data) |
| Sleep / resume | Service `OnPowerEvent`: `PBT_APMSUSPEND`, `PBT_APMRESUMEAUTOMATIC` |
| Lid close/open | `RegisterPowerSettingNotification(GUID_LIDSWITCH_STATE_CHANGE)` |
| Logon / lock / unlock | Service `OnSessionChange` |
| Shutdown / boot | Persist `last_alive_at` every 30 s in SQLite; on boot, gap = boot time − last_alive_at |
| Secrets at rest | DPAPI (`ProtectedData`, LocalMachine scope) for the device token |

**Sampling** (defaults; every value comes from `monitoring.yaml` and updates live)

| Data | Interval | Sent |
|---|---|---|
| Active window | every 10 s, merged into spans when unchanged | batch every 2 min |
| Idle check | every 10 s; idle after 5 min without input | inside activity batch |
| Screenshot | every 10 min ± 30 s jitter | immediately (queued if offline) |
| Heartbeat | every 2 min | — |
| `last_alive_at` | every 30 s | local only |

### 3.2 Browser extension (`browser-extension/`)

- Manifest V3, TypeScript (built with `tsc`, no bundler needed), tests with Vitest.
- Permissions: `tabs`, `idle`, `alarms`, `storage`, `nativeMessaging`.
- Records `{domain, title, started_at, ended_at}` for the active tab of the focused window.
- Sends to `Monitor.NativeHost` via native messaging (no server credentials in the browser).
- Force-installed with `ExtensionInstallForcelist` from the Chrome Web Store as an **unlisted** item. Self-hosted `.crx` force-install only works on domain-joined / managed PCs.
- Policies (`deploy/policies/apply-browser-policies.ps1`): incognito / InPrivate, guest mode and new profiles off; `NativeMessagingUserLevelHosts=0` so a user cannot register a fake host.
- Records domain + title. With `tracking.record_links: true` also the page link, never its login, `?query` or `#fragment` (removed in the browser and again on the server).
- Does nothing when the service reports state ≠ `WORKING`.

### 3.3 Backend (`backend/`) — built

| Layer | Library |
|---|---|
| Web framework | FastAPI, Uvicorn (4 workers in production) |
| ORM / migrations | SQLAlchemy 2 (async) + asyncpg; Alembic (`alembic/versions/`) |
| Validation | Pydantic v2, pydantic-settings |
| Scheduled jobs | `python -m app.scheduler` — one asyncio process; intervals read from the config file every cycle |
| Realtime | FastAPI WebSockets; Redis pub/sub fans messages out across API workers and the scheduler |
| CRM client | httpx (async) — `CrmApiClient`, `CrmDbClient` (stub until CRM schema is shared), `FakeCrmClient` (dev/tests) |
| Auth | PyJWT (dashboard + SSO), Argon2 (admin passwords), SHA-256-hashed device tokens |
| Crypto | `cryptography` AES-256-GCM for screenshot files |
| Images | Pillow (downscale, WebP, thumbnails) |
| Tests | pytest + pytest-asyncio, httpx ASGI client, SQLite — `pytest` runs 29 tests |

**Code layout**

```
backend/
├── config/monitoring.yaml     # CENTRAL RUNTIME CONFIG (see §10)
├── app/
│   ├── main.py                # FastAPI app, routers, lifespan
│   ├── scheduler.py           # scheduler process entry point
│   ├── jobs.py                # poll_crm, sync_employees, detect_offline, escalate, daily_summaries, purge
│   ├── cli.py                 # create-admin, init-db, check-config
│   ├── models.py              # all tables
│   ├── core/
│   │   ├── settings.py        # .env: secrets + infrastructure (prod refuses default secrets)
│   │   ├── runtime_config.py  # monitoring.yaml: validate, watch, overrides, push
│   │   ├── db.py              # engine, sessions, UTC datetime type
│   │   └── security.py        # tokens, passwords, JWT, signed URLs, AES-GCM
│   ├── api/
│   │   ├── agent.py           # /api/agent/*  (laptops)
│   │   ├── ws.py              # /ws/agent     (live push to laptops)
│   │   ├── crm.py             # /api/crm/*    (CRM pages)
│   │   ├── admin.py           # /api/admin/*, /api/files/* (dashboard)
│   │   ├── dev.py             # /api/dev/crm/* (fake CRM, dev only)
│   │   ├── common.py, deps.py, schemas.py
│   └── services/
│       ├── attendance.py      # working-time intervals, device state, push
│       ├── crm_client.py      # CRM adapters
│       ├── crm_sync.py        # apply CRM changes, purge break-time data, employee sync
│       ├── lock_engine.py     # 20-minute rule, unlock requests, admin decisions, escalation
│       ├── activity.py        # ingestion + productivity categories
│       ├── screenshots.py     # encrypted storage
│       ├── reports.py         # daily summaries
│       ├── alerts.py          # alerts + audit log
│       └── realtime.py        # WebSocket hub (Redis pub/sub)
├── alembic/                   # migrations
└── tests/                     # config, attendance/tracking, lock flows
```

### 3.4 Dashboard (`dashboard/`) — built

- React 19 + Vite + TypeScript, Tailwind CSS 4, Recharts (loaded only on Reports), React Router 7 (hash routes). No extra state library; served by nginx from `deploy/www`.
- Opened from the CRM with SSO (signed JWT) or directly by admins (email + password).
- Pages: Live status · Employee day view (timeline + screenshot strip) · Reports · Unlock requests · Alerts · **Config editor** (edits `monitoring.yaml` through the API, validates before saving) · Devices & enrollment · Audit log.

### 3.5 Deployment (`deploy/`)

`docker-compose.yml` on the KVM 2 VPS:

| Service | Image | Notes |
|---|---|---|
| `nginx` | nginx:1.27-alpine | Plain HTTP on 127.0.0.1:8081 behind the host nginx (TLS there), serves dashboard build + extension update files, proxies `/api` and `/ws`, rate limits |
| `api` | `backend/Dockerfile` | runs `alembic upgrade head`, then Uvicorn with 4 workers |
| `scheduler` | same image | `python -m app.scheduler` (exactly one instance) |
| `postgres` | postgres:16-alpine | volume `/data/postgres` |
| `redis` | redis:7-alpine | pub/sub only, no persistence |

Volumes: `/data/postgres`, `/data/screenshots`, `deploy/config/` (holds the live `monitoring.yaml`, shared by `api` and `scheduler`).

---

## 4. Device state machine

The **server** owns the state. The agent caches the last state and obeys it.

```
                 punch_in (CRM)
   ┌──────────┐ ───────────────▶ ┌──────────┐  break_start   ┌─────────┐
   │ OFF_DUTY │                  │ WORKING  │ ─────────────▶ │  BREAK  │
   │ no track │ ◀─────────────── │ tracking │ ◀───────────── │ paused  │
   └──────────┘   punch_out      └────┬─────┘   break_end    └─────────┘
        ▲                             │ reopened after >20 min
        │ punch_out                   │ of working-time gap
        │ (release_on_punch_out)      ▼
        │                        ┌──────────┐   admin approves      back to
        └─────────────────────── │  LOCKED  │ ────────────────────▶ WORKING
                                 └──────────┘
```

| State | Tracking | Screenshots | Lock possible | Tray icon |
|---|---|---|---|---|
| `OFF_DUTY` | no | no | no | grey "Off" |
| `WORKING` | yes | yes | yes | green "Monitoring" |
| `BREAK` | no | no | no | yellow "Break" |
| `LOCKED` | no | no | — | red "Locked" |

- A **break never unlocks** a locked laptop (otherwise: start break → unlocked → end break).
- **Punch-out releases** a lock only when `lock.release_on_punch_out: true` (shipped: `false`, only an admin unlocks) and `lock.idle_lock_always` is off.
- **`lock.idle_lock_always: true`**: no mouse or keyboard for `lock.idle_lock_min` locks in `OFF_DUTY`, `BREAK` and `WORKING`, whether or not the CRM answers. Only the working part of the idle time is saved as `working_gap_min`. Sleep never counts (closed laptops have the rule above). Still off: `lock.enabled: false`, `idle_lock_min: 0`, a removed or not enrolled laptop.
- A **removed laptop** is never left locked: when its token is refused (401) it drops the lock screen.
- `OFFLINE` is not a state; it is derived from a missing heartbeat (`alerts.offline_after_min`).

---

## 5. Key flows

### 5.1 CRM polling (every `crm.poll_seconds`, default 30 s)

```mermaid
sequenceDiagram
    participant S as Scheduler
    participant CRM
    participant DB as PostgreSQL
    participant R as Redis pub/sub
    participant API as API worker (WS hub)
    participant A as Agent

    S->>CRM: GET /api/attendance/changes?since=<cursor>
    CRM-->>S: changes[] + server_time
    S->>DB: store crm_events (idempotent), update work_sessions / breaks, advance cursor
    S->>DB: delete activity + screenshots captured after the real break/punch-out time
    S->>R: publish {device_id, state.changed}
    R->>API: fan-out
    API->>A: WS {type: "state.changed", state: "BREAK"}
```

- Cursor in `crm_sync_state`; every CRM event id is stored once (`crm_events`), so repeats are ignored.
- Employee/manager/department sync every `crm.employee_sync_minutes`.
- 3 failed polls → `crm.sync_failed` alert. While the CRM cannot be checked, **no new locks** (`lock.lock_when_crm_unreachable: false`).

**CRM adapter interface** (`app/services/crm_client.py`):

```python
class CrmClient(Protocol):
    async def attendance_changes(self, cursor: str | None) -> AttendanceBatch: ...
    async def attendance_for(self, employee_id: str, start: datetime, end: datetime) -> list[AttendanceChange]: ...
    async def employees(self) -> list[CrmEmployee]: ...
```

### 5.2 Auto-lock and admin approval

```mermaid
sequenceDiagram
    participant A as Agent
    participant API as Backend
    participant CRM
    participant AD as Admin (dashboard or CRM page)

    A->>API: POST /api/agent/lock-events {closed_at, reopened_at}
    API->>CRM: fresh poll for this employee
    API->>API: working_gap = gap − breaks − off-duty
    alt working_gap > threshold AND employee is WORKING now
        API-->>A: {action: "lock", lock_event_id, message, reasons}
        A->>A: full-screen lock on all monitors
        A->>API: POST /api/agent/unlock-requests {reason_code, reason_text}
        API->>AD: alert lock.requested (pending list)
        AD->>API: POST .../unlock-requests/{id}/decision {approved}
        API-->>A: WS {type: "unlock.approved"}
        A->>A: remove lock, back to WORKING
    else otherwise
        API-->>A: {action: "none", reason}
    end
```

**Decision reasons returned to the agent:** `below_threshold`, `lock_disabled`, `crm_unreachable`, `gap_outside_working_time`, `not_working_now` (gap recorded, no lock), `duplicate`, `locked`.

**Who can approve:** owner / HR / IT admins; a manager admin for their own team (manager or backup approver); in the CRM, the employee's manager or backup approver (`X-Actor`). Rejected → stays locked, employee may send a new request. No decision in `lock.escalate_after_min` → request handed to the backup approver + `lock.escalated` alert.

**No network on reopen (agent rule):** the agent locks using its cached state if the gap rule is met, shows "Connecting…" with a Wi-Fi picker, and sends the report as soon as it is online; only an admin decision unlocks it. There is **no offline / OTP unlock**.

**Lock screen implementation**
- v1: borderless top-most window per monitor from `Monitor.Tray`; low-level keyboard hook blocks Alt+Tab / Win key; Task Manager disabled by GPO. Ctrl+Alt+Del cannot be blocked → while the server state is `LOCKED`, the lock screen is shown again at every sign-in.
- v2 (after pilot): custom Windows Credential Provider adding the approval step to the Windows sign-in screen.

### 5.3 Screenshot pipeline

1. Tray captures all monitors → JPEG (`tracking.screenshot_quality`) → service queues it in SQLite → uploads `POST /api/agent/screenshots`.
2. Server stores it **only if `taken_at` is inside working time**, downscales to `tracking.screenshot_max_width`, makes a 320 px thumbnail, encrypts both (AES-256-GCM) under `/data/screenshots/YYYY/MM/DD/<device>/`.
3. Dashboard lists them with **signed URLs** valid 10 min; each listing is written to the audit log.
4. Deleted after `retention.screenshots_days` (default 15).
5. With `tracking.screenshot_per_monitor` each monitor is its own picture with the same `taken_at`; reports count moments, not pictures.

### 5.4 Enrollment

1. Admin: `POST /api/admin/enroll-tokens {crm_employee_id}` → one-time token (72 h) + ready-made install command.
2. IT installs (as Administrator, from the built `dist\MonitorAgent` folder): `powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "https://mon.example.com" -EnrollToken "..."`.
3. Agent calls `POST /api/agent/register` → `{device_id, device_token, state, config, config_version}`; token stored with DPAPI; enrollment token is burned.

---

## 6. Database

Source of truth: `backend/app/models.py`; production schema via `alembic upgrade head`.

| Table | Purpose |
|---|---|
| `employees` | Mirrored from CRM: CRM id, name, department, manager, backup approver, status |
| `devices` | One per laptop: hashed token, state, last seen, last screenshot, tray alive |
| `enroll_tokens` | One-time enrollment tokens |
| `crm_events` | Every attendance event received (idempotency + audit) |
| `work_sessions`, `breaks` | Attendance derived from CRM events |
| `crm_sync_state` | Poll cursors, last success, failure count |
| `activity_events` | App and web spans (clipped to working time), category |
| `screenshots` | Metadata; files encrypted on disk |
| `open_items` | Everything that was open (`tracking.open_items_enabled`): windows, tabs, programs (`tracking.background_programs`). Never counted as work. Seen by owner / HR / IT, every look is in the audit log. Kept `retention.open_items_days` |
| `lock_events` | Gap window, working minutes, status (`locked`/`pending`/`approved`/`rejected`/`released`/`recorded`) |
| `unlock_requests` | Reason, approver, escalation, decision, who decided |
| `daily_summaries` | Per employee per day (config timezone) |
| `alerts` | `lock.requested`, `lock.rejected`, `lock.escalated`, `agent.offline`, `agent.tampered`, `crm.sync_failed`, `extension.silent` (browser used, no tab reported), `browser.other` (a browser from `tracking.other_browsers` is open) |
| `admin_users` | Dashboard users and roles (`owner`, `hr`, `it`, `manager`) |
| `audit_log` | Logins, screenshot views, decisions, config changes, revocations |

Category rules and all settings are **not** in the database — they are in `monitoring.yaml`.

---

## 7. API

Interactive docs (dev/staging): `http://<server>/api/docs`.

### 7.1 Agent API — header `Authorization: Device <device_token>`

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/agent/register` | `{enroll_token, hostname, agent_version}` → device token, state, config |
| GET | `/api/agent/state` | `{state, lock_event_id, lock_status, config, config_version, server_time}` |
| POST | `/api/agent/heartbeat` | `{agent_version, tray_alive, queue_len}` → `{server_time, state, config_version}` |
| POST | `/api/agent/events` | `{events: [{source: app\|web, started_at, ended_at, app_name, window_title, domain, is_idle}]}` |
| POST | `/api/agent/screenshots` | multipart: `taken_at`, `monitor_count`, `monitor` (1-16, only with `screenshot_per_monitor`), `file`. Sent again: stored once |
| POST | `/api/agent/open-items` | `{items: [{kind: window\|tab\|program, item, app_name, title, domain, url, system, sound_sec, started_at, ended_at}]}`, max 2000. One row per item and working period; sent again while open, only its end moves forward |
| POST | `/api/agent/lock-events` | `{closed_at, reopened_at}` → `{action, lock_event_id, working_gap_min, reason, message?, reasons?}` |
| POST | `/api/agent/unlock-requests` | `{lock_event_id, reason_code, reason_text}` |
| WS | `/ws/agent` | header `Authorization: Device <token>` or `?token=` |

**WebSocket messages (server → agent):** `hello` (full state + config), `state.changed`, `unlock.approved`, `unlock.rejected`, `config.updated`, `pong`. Agent may send `{"type": "ping"}`. If `config_version` in a heartbeat differs from the agent's, it re-reads `/api/agent/state`.

### 7.2 CRM API — header `X-Api-Key` (decisions also `X-Actor: <CRM employee id>`)

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/crm/live-status` | State of every employee and device |
| GET | `/api/crm/team-day?date=` | Everyone in one call: live state, the app or site in use now, and the day's numbers (a past day is read as saved) |
| GET | `/api/crm/alerts?since=&open_only=` | Alerts |
| GET | `/api/crm/reports/daily?employee_id=&date=` | Daily summary |
| GET | `/api/crm/reports/range?employee_id=&from=&to=` | Up to 92 days, with totals |
| GET | `/api/crm/unlock-requests?status=pending&manager_id=` | Pending approvals |
| POST | `/api/crm/unlock-requests/{id}/decision` | `{decision: approved\|rejected, comment}` |
| POST | `/api/crm/attendance/sync-now` | Poll the CRM immediately |
| POST | `/api/crm/attendance/push` | `{changes:[…]}` (same shape as §7.3): the CRM sends events the moment it saves them. Applied once per id, so a push and a poll of the same event never double up. Unknown employee → employee sync first. Max 500 items |
| POST | `/api/crm/employees/push` | `{employees:[…]}`: just the people the CRM changed (approved, disabled, new manager). Only `exited` revokes laptops |
| GET | `/api/crm/sso?token=<jwt>` | Browser SSO into the dashboard: HS256 JWT `{sub: crm_employee_id, iat, exp}` signed with `CRM_SSO_SECRET`; `exp − iat` ≤ 5 min (required) |

**We push to the CRM too** (`app/services/crm_push.py`): the moment a transaction that adds an alert, changes a
laptop's state, or creates/decides an unlock request commits, `POST {CRM_BASE_URL}/api/monitoring/push`
`{alerts:[…], devices:[…], unlock_requests:[…]}` (CRM employee ids, `X-Api-Key` = `CRM_API_KEY`). The CRM rings the
right bells and reloads open monitoring pages at once. Only with `CRM_MODE=api`; a failed push is logged, never
fails our work, and the CRM catches up on alerts by itself.

### 7.3 What the CRM must provide (Option A — API, header `X-Api-Key`)

| Method | Path | Returns |
|---|---|---|
| GET | `/api/attendance/changes?since=<iso or server_time>` | `{server_time, changes: [{id, employee_id, event, at, break_type?}]}` |
| GET | `/api/attendance/events?employee_id=&from=&to=` | `{changes: [...]}` same shape, one employee |
| GET | `/api/employees` | `[{employee_id, name, email, department, manager_id, backup_approver_id?, status}]` |

`event` ∈ `punch_in`, `punch_out`, `break_start`, `break_end`, `leave`. Timestamps must include a timezone offset. Option B (read-only DB) is implemented in `CrmDbClient` once the CRM schema is shared.

### 7.4 Admin API — `Authorization: Bearer <jwt>` from `POST /api/admin/auth/login`

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/login`, `GET /me` |
| People | `GET /employees`, `GET /live-status`, `GET /devices`, `POST /devices/{id}/revoke`, `POST /enroll-tokens` |
| Activity | `GET /timeline?employee_id=&date=`, `GET /screenshots?employee_id=&date=` (signed image URLs) |
| Reports | `GET /reports/daily`, `GET /reports/range` |
| Locks | `GET /unlock-requests?status=`, `POST /unlock-requests/{id}/decision` |
| Alerts | `GET /alerts`, `POST /alerts/{id}/resolve` |
| **Config** | `GET /config`, `POST /config/validate`, `PUT /config`, `GET /config/effective?employee_id=` (owner / IT only) |
| Audit | `GET /audit-log` (owner / HR) |

All under `/api/admin`. Managers only see and decide for their own team.

---

## 8. Security

| Area | Control |
|---|---|
| Transport | HTTPS only (TLS 1.2+), HSTS; WS over `wss://` |
| Device auth | 256-bit random token, stored hashed (SHA-256) on server, DPAPI on laptop; revocable |
| CRM auth | `CRM_INBOUND_API_KEY` (+ optional Nginx IP allow-list) |
| Dashboard auth | JWT (12 h) after email + Argon2 password; SSO from CRM; 2FA planned |
| Authorization | owner/HR/IT: everything; manager: own team, no screenshots, no config; config edit: owner/IT |
| Screenshots | AES-256-GCM per file; key only in `.env` (`SCREENSHOT_KEY`); signed URLs 10 min |
| Audit | Logins, screenshot views, decisions, config changes, revocations → `audit_log` |
| Startup guard | `ENV=prod` refuses to start with default secrets, fake CRM or SQLite |
| Rate limits | Nginx `limit_req` on login and `/api/agent/*` |
| Backups | Nightly `pg_dump` + screenshots to off-server storage |

**Laptop hardening (IT, via GPO/Intune or `.reg` files)**

| Setting | Value |
|---|---|
| Employee Windows accounts | Standard user (no admin) |
| `DisableTaskMgr` | 1 |
| Chrome `IncognitoModeAvailability` | 1 |
| Chrome `BrowserGuestModeEnabled` | 0 |
| Chrome `DeveloperToolsAvailability` | 2 |
| Chrome / Edge `ExtensionInstallForcelist` | `<ext-id>;https://<server>/ext/update.xml` |
| Edge `InPrivateModeAvailability` | 1 |
| AppLocker | Block other browsers |
| Service recovery | Restart on every failure |

**Tamper detection (scheduler, every minute):** no heartbeat for `alerts.offline_after_min` while `WORKING` → `agent.offline`; no screenshot for `alerts.screenshot_gap_min` of working time, or tray app not running → `agent.tampered`.

---

## 9. Capacity (KVM 2: 2 vCPU · 8 GB RAM · 100 GB NVMe — confirm plan)

| Resource | Estimate for 200 laptops |
|---|---|
| Requests | ~20 screenshot uploads/min, ~100 event batches/min, ~100 heartbeats/min, 2 CRM polls/min |
| WebSockets | 200 concurrent |
| RAM | Postgres 2 GB · API 1 GB · scheduler 0.2 GB · Redis 0.25 GB · OS 1 GB → ~3 GB spare |
| Disk | OS/Docker/logs 15 GB · screenshots 15 days ~22 GB per monitor (with `screenshot_per_monitor`; uploads and their CPU grow the same way) · DB year 1 ~10 GB → ~32 GB free |
| Bandwidth | ~1.5 GB/day upload |

---

## 10. Configuration

Two files, two purposes:

| File | Holds | Changed how | Restart? |
|---|---|---|---|
| `backend/config/monitoring.yaml` (on the server: `deploy/config/monitoring.yaml`) | **All behaviour**: tracking on/off, screenshot interval/quality/size, idle threshold, heartbeat, which CRM break types pause tracking, lock on/off, lock threshold, unlock reasons, lock message, escalation time, CRM poll interval, alert thresholds, retention, productivity rules, per-department and per-employee overrides | Edit the file on the server, or dashboard → Config (`PUT /api/admin/config`) | **No** — applied within ~5 s and pushed to every connected laptop |
| `deploy/.env` | Secrets and infrastructure: database, Redis, JWT secret, screenshot key, CRM URLs and keys, public URL | Edit file | Yes (`docker compose up -d`) |

**How the config file is handled**
- Every save is validated (types, ranges, unknown keys, every override). An invalid file is **rejected and the last good version keeps running**; the error is shown by `GET /api/admin/config` and `/api/health`.
- Saves through the API are atomic and keep `monitoring.yaml.bak`; every change is audit-logged with old/new version.
- Overrides apply in order **base → department → employee**:

```yaml
overrides:
  departments:
    Sales:
      tracking: { screenshot_interval_min: 15 }
  employees:
    EMP-1042:
      lock: { enabled: false }
```

- Check a file before uploading: `python -m app.cli check-config`.
- See what one person actually gets: `GET /api/admin/config/effective?employee_id=EMP-1042`.

---

## 11. Repository layout

```
monitering/
├── README.md
├── docs/
│   ├── ARCHITECTURE.md        # this file
│   └── PLAN.md                # phases, tasks, milestones
├── backend/                   # FastAPI + scheduler (built) — see §3.3
├── dashboard/                 # React + Vite + TS (built)
├── agent-windows/             # .NET 10 solution (built)
│   ├── Monitor.Core/  Monitor.Service/  Monitor.Tray/  Monitor.NativeHost/
│   ├── install/               # build / install / uninstall scripts
│   └── Monitor.Tests/
├── browser-extension/         # MV3 + TypeScript (built)
└── deploy/
    ├── docker-compose.yml
    ├── nginx/monitoring.conf
    ├── .env.example
    ├── config/                # live monitoring.yaml on the server (created on first start)
    └── policies/              # Chrome/Edge policy script
```

---

## 12. Design decisions

| # | Decision | Reason |
|---|---|---|
| D1 | CRM is source of truth for attendance; monitoring never edits attendance | One truth; no disputes |
| D2 | CRM **pushes** every change the moment it is saved (`/api/crm/attendance/push`, `/employees/push`); the 30 s poll is the safety net | Our CRM (kjs_m) can push; no polling wait (28 Nov 2026) |
| D3 | Fresh per-employee poll before every lock decision | Removes the polling lag from lock decisions |
| D4 | Retroactive deletion of data captured after the real break/punch-out time | Nothing is kept from break time |
| D5 | Lock decided on resume/boot, not while closed | A sleeping laptop cannot run code |
| D6 | Service + tray split | Session 0 cannot capture screens |
| D7 | Extension talks to local agent via native messaging | No server secrets in the browser; one upload path |
| D8 | Screenshots on encrypted local disk | Single VPS; can move to S3 later |
| D9 | Incognito disabled by policy, not tracked | Extensions cannot be forced into incognito |
| D10 | No keylogging, webcam, mic, page content | Not needed; lower legal risk |
| D11 | **One central config file**, hot-reloaded and pushed to laptops | Change behaviour from the server without redeploying or touching laptops |
| D12 | Simple asyncio scheduler process instead of Celery | 6 periodic jobs for 200 laptops; fewer moving parts and less RAM on KVM 2 |
| D13 | **Admin approval is the only way to unlock** (no offline OTP) | Company decision |
| D14 | A break never unlocks; since 1 Dec 2026 neither does punch-out (`release_on_punch_out: false`) | Prevents "start break" or "check out and in from a phone" to escape the lock |
| D15 | No new locks while the CRM is unreachable (configurable) | Avoids wrongly locking someone who was on a break the server can't see |
| D16 | Agent on **.NET 10 LTS**, self-contained build | .NET 8 support ended Nov 2026; laptops need no .NET installed |
| D17 | Screenshots sent as **JPEG**, stored as WebP by the server | No extra imaging library on the laptop; the server already re-encodes, thumbnails and encrypts |
| D18 | **PowerShell installer** first, MSI later | Works with Intune / GPO scripts / RMM today; check WiX licensing (Open Source Maintenance Fee for v6+) before adding an MSI |
| D19 | Lock screen shown **immediately** if the laptop was closed while WORKING; removed if the server answers "no lock" | Works offline (no network on reopen) and never needs an offline unlock |
| D21 | Idle lock (`lock.idle_lock_min`) uses the same lock and admin approval as a closed laptop. With `lock.idle_lock_always` it ignores breaks, attendance and the CRM (so D15 does not apply to it) | Company decision (1 Dec 2026) |
| D20 | Gap detection by persisted `last_alive` + wall-clock jumps + lid events (not only power events) | Catches shutdown, sleep, hibernate and lid-closed-but-awake with one rule |
