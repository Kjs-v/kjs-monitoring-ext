# Project Plan — Employee Monitoring System

> Version 1.1 · 2026-11-26 · Target go-live: **week 14** after kickoff
> Architecture: [ARCHITECTURE.md](ARCHITECTURE.md)
> Progress: **P1 backend done** (29 tests) · **P2/P4 Windows agent code done** (35 tests, end-to-end tested). **P3 extension + policies done** · **P5 dashboard done** (8 tests). Next: CRM screens, laptop pilot, deploy to the VPS.

---

## 1. Goal

Ship a monitoring system for **200 company Windows laptops** that:

1. Tracks apps, websites, idle time and takes a screenshot every 10 minutes — **only while punched in on the CRM and not on a break**.
2. Blocks incognito / InPrivate / guest browsing.
3. Locks a laptop that was closed/off for **more than 20 minutes of working time**, unlocked **only by admin approval** (dashboard or CRM).
4. Shows live status, reports and approvals **inside the existing CRM**.
5. Is controlled from **one central config file** on the server (`monitoring.yaml`), applied live.

Employee monitoring consent is already collected by the company.

---

## 2. Team & tools

| Role | Load | Owns |
|---|---|---|
| Windows developer (C#) | full-time | `agent-windows/`, installer, lock screen |
| Full-stack developer (Python + React) | full-time | `backend/`, `dashboard/`, `browser-extension/`, `deploy/` |
| CRM developer | part-time (~30%) | CRM polling endpoints, CRM pages for reports/approvals, SSO |
| IT admin | part-time | Laptop accounts, GPO/Intune policies, rollout |

**Dev machines need:** Windows 10/11 · Visual Studio 2022 (or Rider) with **.NET 10 SDK** (or newer) · Python 3.12+ · Node 20+ · Docker Desktop (optional locally) · Git.

---

## 3. Timeline

| Week | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 | 13 | 14 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| P0 Setup, CRM contract | ██ | ██ | | | | | | | | | | | | |
| P1 Backend core + CRM polling ✅ | | | ██ | ██ | ██ | | | | | | | | | |
| P2 Windows agent: tracking | | | | ██ | ██ | ██ | ██ | | | | | | | |
| P3 Browser extension + policies | | | | | | ██ | | | | | | | | |
| P4 Auto-lock (agent side) | | | | | | | | ██ | ██ | ██ | | | | |
| P5 Dashboard + CRM screens | | | | | | | | | ██ | ██ | ██ | | | |
| P6 Pilot (10 laptops) | | | | | | | | | | | | ██ | ██ | |
| P7 Rollout (200 laptops) | | | | | | | | | | | | | | ██ |

Milestones: **M1** CRM contract agreed · **M2** backend receives CRM state ✅ (fake CRM) · **M3** agent uploads real data · **M4** lock/unlock end-to-end on a laptop · **M5** feature complete · **M6** pilot sign-off · **M7** go-live.

---

## 4. Phases and tasks

### P0 — Setup & CRM contract

**Repo & infra**
- [x] `git init`, folder skeleton, `.gitignore`
- [ ] Remote repo + branch protection on `main`
- [ ] VPS: Ubuntu 24.04, SSH keys only, UFW (22, 80, 443), fail2ban, Docker + Compose
- [ ] Domain/subdomain → VPS, Let's Encrypt certificate
- [ ] Off-server backup target

**CRM contract (with CRM developer)**
- [ ] Decide **Option A (API)** or **Option B (read-only DB)** for polling
- [ ] CRM implements `GET /api/attendance/changes`, `GET /api/attendance/events`, `GET /api/employees` (ARCHITECTURE §7.3)
- [ ] Agree break types (all CRM breaks pause tracking by default: `attendance.pause_break_types: ["*"]`)
- [ ] Agree where reports/approvals appear in the CRM and the SSO JWT
- [ ] CRM test environment + API keys

**Laptops (IT)**
- [ ] Confirm Windows versions, admin rights, AD / Azure AD / Intune
- [ ] Choose 10 pilot users across 2–3 departments
- [ ] Set backup approvers in the CRM

---

### P1 — Backend core + CRM polling ✅

- [x] FastAPI project, settings (`.env`), health check `/api/health`
- [x] **Central runtime config `config/monitoring.yaml`**: validation, hot reload, department/employee overrides, push to laptops, admin API, `.bak`, audit
- [x] SQLAlchemy models + Alembic initial migration (PostgreSQL and SQLite)
- [x] Device enrollment (one-time tokens) and device-token auth
- [x] `/agent/state`, `/agent/heartbeat`, `/agent/events`, `/agent/screenshots` (encrypt, downscale, thumbnail)
- [x] WebSocket hub `/ws/agent` with Redis pub/sub fan-out
- [x] CRM adapters: `CrmApiClient`, `FakeCrmClient` (+ dev endpoints); `CrmDbClient` stub
- [x] Scheduler process: CRM poll (30 s), employee sync, offline/tamper alerts, escalation, daily summaries, retention purge
- [x] State machine + push; break never unlocks; punch-out releases lock
- [x] Retroactive purge of data captured after the real break/punch-out time
- [x] Lock engine: 20-minute working-gap rule, fresh CRM check, idempotent reports
- [x] Unlock requests, **admin-only approval** (dashboard + CRM), rejection, escalation
- [x] CRM API: live status, alerts, reports, approvals, sync-now, SSO
- [x] Admin API: login, employees, devices, enroll tokens, timeline, screenshots (signed URLs), reports, alerts, config, audit log
- [x] Productivity categories (app + domain, department-specific)
- [x] Production guard (refuses default secrets / fake CRM / SQLite)
- [x] Dockerfile, docker-compose, Nginx config, `.env.example`
- [x] 29 automated tests
- [ ] `CrmApiClient` tested against the real CRM test environment
- [ ] `CrmDbClient` (only if Option B is chosen)
- [ ] CI pipeline running `pytest` + `ruff`

---

### P2 — Windows agent: tracking (weeks 4–7) — code done, laptop pilot pending

- [x] .NET 10 solution with `Core`, `Service`, `Tray`, `NativeHost`, `Tests` (35 tests)
- [x] `Core`: API client (retry classification), SQLite queue, DPAPI token store, config model matching `agent_payload`
- [x] `Service`: Worker service, enrollment on first run, WebSocket client (hello / state.changed / config.updated / unlock.*) with reconnect + jitter
- [x] `Service`: start tray in user session (`WTSQueryUserToken` + `CreateProcessAsUser`), checked every 5 s and on logon/resume
- [x] `Service` ↔ `Tray` named-pipe protocol (only exes from the install folder may connect)
- [x] `Tray`: foreground window sampler → merged spans (`tracking.activity_sample_sec`)
- [x] `Tray`: idle detection (`tracking.idle_threshold_min`)
- [x] `Tray`: multi-monitor screenshot → JPEG (`screenshot_interval_min`, jitter, quality, max width); server stores WebP
- [x] `Tray`: tray icon `Monitoring / Break / Off / Locked`
- [x] `Service`: power/session events, `last_alive` every 15 s
- [x] Obey server state and live config changes (heartbeat polls state if the WebSocket is down)
- [x] Offline mode: queue to SQLite, flush on reconnect
- [x] Installer: `install/build.ps1` (self-contained) + `install.ps1` (silent, `-ServerUrl -EnrollToken`, service recovery, locked-down data folder) + `uninstall.ps1`
- [x] End-to-end test against the backend: enroll → WORKING → activity + screenshot stored → break pauses → config change applied → 30-min gap locks → request → admin approves → unlocked
- [ ] Pilot on a real laptop for a full day (tray app, real screenshots, sleep/lid)
- [ ] Code-signing certificate (sign the three exes; avoids SmartScreen/AV warnings)
- [ ] Resource check: < 2 % CPU, < 150 MB RAM
- [ ] Optional: MSI wrapper for Intune/GPO

**Done when:** a test laptop shows correct activity and screenshots for a full day, stops during CRM breaks, picks up a config change within seconds, and survives 1 hour offline without data loss.

---

### P3 — Browser extension + policies (week 6)

- [x] MV3 extension (TypeScript): active tab domain/title/time, 9 tests
- [x] `Monitor.NativeHost` (native messaging → service); `install.ps1 -ExtensionId` registers it for Chrome and Edge
- [x] Distribution decided: Chrome Web Store **unlisted** (works without AD; Edge installs it too). Self-hosted `.crx` only if laptops are domain-joined
- [ ] Publish to the Web Store and put the id in the install command
- [x] `deploy/policies/apply-browser-policies.ps1` (also `install.ps1 -BrowserPolicies`): force-install; incognito / InPrivate / guest / new profiles off; machine-level native hosts only; dev tools optional
- [x] End-to-end: browser → native host → agent → server, categorised; dropped while not working
- [ ] Block other browsers (AppLocker on Enterprise, WDAC via Intune, or standard-user accounts)

**Done when:** sites appear in the timeline; incognito/InPrivate cannot be opened.

---

### P4 — Auto-lock, agent side (weeks 8–10) — code done, laptop pilot pending

Backend part is done. Agent part:
- [x] Detect closed / sleep / shutdown / lid-closed gap on resume and boot; report `/agent/lock-events`
- [x] Full-screen lock window on every monitor with reason picker (`lock.reasons`) and message
- [x] Keyboard hook (Win, Alt+Tab, Alt+Esc, Ctrl+Esc, Alt+F4, Ctrl+Shift+Esc); lock state survives reboot and re-shows at sign-in
- [x] No network: lock from cached state, show "Checking…" + Wi-Fi button, report when online
- [x] Unlock on `unlock.approved`; show admin comment on `unlock.rejected`, allow a new request
- [ ] Try the lock window on a test laptop (multi-monitor, Wi-Fi panel over the lock window)
- [ ] `DisableTaskMgr` GPO tested

**CRM (CRM developer)**
- [ ] Approval card for managers/admins (pending list + Approve/Reject → monitoring API with `X-Actor`)

**Done when:** closing a test laptop for 25 min during working time locks it on reopen and an admin approval unlocks it in < 5 s; closing across a lunch break does not lock.

---

### P5 — Dashboard + CRM screens (weeks 9–11)

**Dashboard (React)**
- [x] Login, SSO entry from CRM (`#/sso?token=`)
- [x] Live status (Working / Break / Off / Locked / Offline), search, department filter, 15 s refresh
- [x] Employee day view: KPIs, timeline, top apps/sites, activity list, screenshot strip + viewer
- [x] Reports: any range up to 92 days, chart, Excel (CSV) export, print to PDF
- [x] Unlock requests (approve / reject with comment, history) & alerts (resolve), menu badges
- [x] **Config editor** for `monitoring.yaml` (validate → save → version shown, effective config per employee)
- [x] Devices, enrollment tokens (copy install command), revoke, audit log with CSV export
- [ ] Org-wide reports (all employees in one table) — add a backend endpoint first

**CRM**
- [ ] Daily summary widget on the attendance page
- [ ] Live status widget
- [ ] "Open monitoring" SSO link

---

### P6 — Pilot, 10 laptops (weeks 12–13)

- [ ] Apply policies + run install.ps1 on 10 laptops
- [ ] Daily check: false locks, missing screenshots, data during breaks (must be zero), agent CPU/RAM
- [ ] Tune category rules and thresholds **in `monitoring.yaml`**
- [ ] Load test: 200 simulated agents on staging — p95 API < 300 ms
- [ ] Backup restore drill

**Exit criteria:** 0 false locks in the last 5 working days · 0 data stored inside break or off-duty time · ≥ 99 % of expected screenshots received · admins confirm reports · restore tested.

---

### P7 — Rollout, 200 laptops (week 14)

- [ ] Convert remaining laptops to standard accounts
- [ ] Push policies + installer in batches of ~50/day
- [ ] Watch enrollment count and offline alerts daily
- [ ] Handover: runbook, admin training

---

## 5. Working conventions

| Topic | Rule |
|---|---|
| Branching | `main` protected; feature branches `feat/<area>-<topic>`; PR review required |
| Commits | Conventional Commits (`feat(agent): ...`, `fix(backend): ...`) |
| Backend | `ruff check`; `pytest` must pass |
| Agent | `dotnet format`; xUnit tests for Core and lock logic |
| Frontend/extension | ESLint + Prettier; Vitest |
| Behaviour changes | Edit `monitoring.yaml` (no code change, no deploy) |
| Secrets | Only in `deploy/.env` on the server; never committed |
| Environments | `dev` (local, SQLite + fake CRM) · `staging` · `prod` (VPS) |

---

## 6. Testing strategy

| Level | What |
|---|---|
| Unit / API (done) | Config validation & overrides, state machine, polling idempotency, break-time purge, categories, lock rule, approvals, escalation, permissions, reports |
| Integration | Real CRM test environment via `CrmApiClient` |
| Agent | Sleep/resume and shutdown; multi-monitor; offline queue; lock screen escape attempts |
| End-to-end | CRM → backend → laptop: punch in, break, close lid 25 min, admin approves |
| Load | 200 simulated agents on staging |

---

## 7. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| CRM has no usable API | Polling blocked | Option B read-only DB adapter |
| Employees have admin rights | Agent can be removed | Standard accounts before pilot |
| No AD/Intune | Manual policy rollout | `.reg` files + IT script |
| False locks (meetings, power cuts) | Frustration | CRM break types, reasons, escalation, pilot gate, per-employee override |
| Laptop locked with no network | Employee blocked | Wi-Fi picker on lock screen; admin approves once online |
| Disk fills on KVM 2 | Uploads fail | Lower `screenshot_quality` / `retention.screenshots_days` in config; disk alert |
| Ctrl+Alt+Del escapes lock | Bypass | Re-lock at sign-in (v1); Credential Provider (v2) |

---

## 8. Open questions

- [ ] Does the CRM expose an API we can poll, or do we read its database (which engine)?
- [ ] Are all laptops on Windows 10 or 11?
- [ ] Do employees currently have admin rights?
- [ ] Is there Active Directory, Azure AD or Intune?
- [ ] Who is the backup approver when a manager is away?
- [ ] Confirm KVM 2 specs (2 vCPU / 8 GB / 100 GB assumed)
