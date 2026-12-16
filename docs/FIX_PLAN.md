# KJS Monitoring: fix plan

Checked against the code on `main` at `0e8bae9` (11 Dec 2026). Every item from the fix list was opened and checked in the code.
Effort: **S** = under half a day, **M** = 1–2 days, **L** = 3+ days.

## What the check found

- **Most items are real.** 33 of the 39 bugs are confirmed. The other 6 are partly true:
  - **M3:** the fixes only make spoofing harder.
  - **M14:** the delay comes mostly from the agent, not the server.
  - **O5:** only retryable errors block the queue.
  - **O6:** unlikely, because only the service writes the queue.
  - **O9:** only admins and NTP can change the clock.
  - **O20:** the IP is only used in the audit log.
- **New, and the most serious: the user can switch on dev mode.** `AgentPaths.DevMode` reads the `MONITOR_AGENT_DEV` env var. The tray and native host inherit the user's environment, and with it set, `PipeClient.cs:63` skips the "is the server really the service" check. Together with M4 (squatting the pipe name), a user can feed the tray a fake "unlocked" status. **Fix first.**
- **Correction to M1/M2:** the server already raises a `tray_not_running` alert (`HeartbeatWorker.cs:22` → `jobs.py:78`). The problem is enforcement on the laptop, not detection.
- **Worse than listed:**
  - **M11:** the native host also drops events in three places: `Program.cs:111` (the `!tracking` drop), `:115` (`Take(1000)`), and `:126` (the `TrySendAsync` result is ignored).
  - **M13:** chunks of 200 are not safe on their own. One event can be about 7 KB, so 200 events is about 1.5 MB, over the host's 1 MB limit. Chunk by count **and** by size.
  - **O16:** revoking a device also leaves its state LOCKED, alerts open and escalation running. Removing an employee in the CRM (`crm_sync.py:283`) has the same bug.
  - **M8:** NUL characters also cause 500s in register/heartbeat, unlock reason, decision comment and login email, not only in activity.
- **Line moved:** O20 is now at `Dockerfile:21`.

---

## Phase 0: close the security holes (about 2 days, all S)

| # | Fix | Where |
|---|---|---|
| NEW | Compile dev mode out of Release (`#if DEBUG` in `AgentPaths.DevMode`) | `Monitor.Core/AgentPaths.cs` |
| M3 | `<StartupHookSupport>false</StartupHookSupport>`. Remove `DOTNET_*`, `COR*`, `CORECLR_*` and `MONITOR_AGENT_*` from the tray's environment block. Check that the `hello` Pid equals `GetNamedPipeClientProcessId` | `Directory.Build.props`, `TrayLauncher.cs`, `TrayHub.cs` |
| M6 + O2 | One `Set-SecureDir` helper for the data folder and the install folder. It refuses reparse points and recreates a folder owned by a non-admin, then runs `takeown /R` → `icacls /setowner Administrators /T` → `icacls /reset /T` → grant SYSTEM/Admins full control, Users read+execute (install folder only) | `install/install.ps1` |
| O4 | Always set `NativeMessagingUserLevelHosts=0` for Chrome and Edge when `-ExtensionId` is given. Remove it in uninstall. **Note:** this also blocks per-user hosts such as password-manager helpers | `install.ps1`, `uninstall.ps1` |
| O3 | Reject `http://` unless the host is loopback. Validate the URL in the installer too | `ConnectionWorker.cs:208` |
| O7 | Faulted BackgroundService → `Environment.Exit(1)` so the SCM restarts it. Check on a VM | `Monitor.Service/Program.cs` |
| O22 | Log status code + path only. No response body (422 bodies echo titles and URLs) | `ApiClient.cs:119` |
| O1 | `env` defaults to `"prod"`. Add `ENV=prod` to the Dockerfile and compose | `app/core/settings.py:20` |
| O19 | `can_decide` returns False when the admin or CRM actor is the employee | `lock_engine.py:181` |
| O13 | Reject images over about 50 M pixels before `load()` | `services/screenshots.py:34` |
| O18 | `since: AwareDatetime \| None` | `api/admin.py:308`, `api/crm.py:35` |
| M7 | Validator on `message`/`idle_message` that runs `.format(threshold=1)`. Also call `agent_payload()` inside `parse_config_text` | `core/runtime_config.py` |
| M8 | Move `open_items._text` to `core/text.py` as `db_text()`. Use it on the 4 activity fields and on every free-text schema field. Extend `test_nul_ids.py` | `services/activity.py`, `api/schemas.py` |

## Phase 1: stop losing or miscounting data (about 4 days)

**Browser extension and native host**
- **M10 (S):** a `statusSeq` counter. `refresh`/`update` return early if they are out of date after an await. Turning tracking off happens synchronously.
- **M12 (S):** `Tracker.lastSeen`. If the gap is over 90 s, close the span at `lastSeen`, not at `now`.
- **O25 + g (S):** on startup, call `chrome.idle.queryState` and `windows.getLastFocused`. The host adds `idle_sec` (from `tracking.idle_threshold_min`) to the status message. The extension then calls `chrome.idle.setDetectionInterval`.
- **M11 + M13 together (M):**
  - The extension keeps each batch with an id until it is acked, and puts it back on disconnect or timeout.
  - Chunks are at most 200 events **and** at most 512 KB.
  - The host acks only after `TrySendAsync` succeeds. Add an ack type in `PipeProtocol.cs`.
  - The host drops events by event time, not by the `!tracking` flag. It removes `Take(1000)` and skips oversized messages instead of exiting.
  - The server drops duplicates on (device, source, started_at).

**Dashboard**
- **M9 (S):** when the session expires in `session.get()`, clear it and notify listeners, and start a timer in `set()`. Layout redirects when `s` is null. Add an ErrorBoundary in `main.tsx`.
- **O23 (S):** try/catch around `JSON.parse`, and fall back to `HTTP <status>`. Add a catch to `void validate()` in Config.tsx.

**Agent queues**
- **O6 (S):** per-row try/catch in `PeekEvents`/`PeekShot`/`PeekLockReport`, which deletes bad rows. Copy the pattern from `PeekOpenItems`.
- **O5 (M):** one try/catch per queue. Only a network error stops all of them. Add an `attempts` column. Lock reports are **never** dropped (dropping them would bypass the lock): raise an alert instead.

**Backend**
- **O16 (S):** a shared `services/devices.revoke_device()` built from the `crm_monitor.py:282` code. Use it from admin.py, crm_monitor.py and crm_sync.py.
- **O11 (S):** lock the device row (as `screenshots.py:102` does) before the `seen` query.
- **O12 (S–M):** split `refresh_employee` into fetch and apply. Commit before the HTTP call to the CRM.
- **O17 (M, migration):** store events for unknown employees with `applied_at = NULL`, and apply them after `apply_employees`. Do not hold the cursor back.

## Phase 2: tray trust and sessions (about 4–5 days; one change to TrayHub)

All of these restructure `TrayHub`, `TrayWatchdog` and `TrayLauncher`, so do them as **one** piece of work.
- **M1 (M):** remove the user-visible mutex. The service decides single-instance and rejects a second tray `hello` from the same session.
- **M2 (S–M):** a tray is "present" only when TrayHub has a verified, connected tray for that session. Keep the launched PID and handle. Relaunch after 30 s.
- **M5 (S–M):** a writer per client with a one-slot "latest status" mailbox and a 3–5 s write timeout. Drop the client on timeout.
- **O8 (L):** run a tray per active session (`WTSEnumerateSessions`). TrayHub sends status per session. **Decision:** which session's user owns the device.
- **M4 (M):** start type `auto`, not `delayed-auto`. If `FirstPipeInstance` fails, find the process holding the pipe, kill it, retry, and report `pipe_squatted` in the heartbeat.
- **O10 (S–M):** the keyboard hook gets its own thread and message loop, and is reinstalled every 30 s while locked.
- **O9 (S):** also check `TickCount64`. If only the wall clock jumped, report `clock_changed` instead of a sleep gap.

## Phase 3: lock at the exact idle time, M14 (about 2 days, after O12)

- **Agent:**
  - `IdleLockRule.Reported` keeps the real idle start and only schedules a re-report.
  - Re-report with the same `closed_at` and a growing `reopened_at`.
  - `GapWorker.OnIdle` writes `last_gap_end` only after a "lock" answer, under its own key, so a dropped report does not trim the idle time.
- **Server:**
  - On "none", return `count_from` (the start of the working interval). The agent restarts the count from there, not from now.
  - Decide from stored CRM data, not a live CRM call.
- **Test on a real laptop:** idle that starts before punch-in, idle during and after a break, sleep, and the lid.

## Phase 4: productivity rework (about 4–5 days)

Do b–e as **one rewrite** of `build_daily_summary` around a per-employee timeline. That also makes O11 duplicates harmless.
- **a. Productive %**
  - Now: `productive / (productive + neutral + unproductive)` (`reports.py:104`). Neutral **is** in the denominator; idle and time with no activity are not.
  - Change to the agreed formula (see decisions). Store `active_min` and `neutral_min`, and add a `DailySummary` column (migration).
- **b. Idle from the last input.**
  - The agent starts the idle span at `now - IdleTime`. Today `ActivitySampler.cs:50` begins it 5 min later.
  - Idle overrides overlapping active spans at report time.
- **c. Categorise when the report is built.**
  - Now the category is stored per row at ingest (`activity.py:107`). Call `categorize()` in the summary and in both timeline endpoints instead.
  - Add `config_version` to `DailySummary` and rebuild a summary when it differs. Add an admin "rebuild range" action.
  - This works only for days whose raw activity is still kept.
- **d. Extension minutes only.**
  - Replace the whole-day `has_web` flag (`reports.py:45`) with interval coverage per device.
  - Browser time the extension does not cover keeps the app category. `api/common.py:82` needs the same change.
- **e. Two laptops.** A sweep over each employee's timeline: every minute is counted once, and active beats idle.
- **f. Rules.**
  - Add `ms-teams.exe`/`teams.exe`, `zoom.exe` and `slack.exe` as app rules.
  - Add `teams.microsoft.com`, `teams.live.com`, `zoom.us`, `slack.com` and the CRM domain as domain rules.
  - The file is `config/monitoring.yaml:87`.
- **g.** Done in Phase 1 (O25 + g).

## Phase 5: emergency unlock codes (about 6–8 days)

Needs Phase 0 first: M6/O2, so `agent.db` is unreadable to the user, and O19. Also needs O16 (the shared revoke logic).

**Code format:** `K7-XXXX-XXXX-XXXX`. The first part is a public id, so a laptop checks one hash instead of N. The secret is about 60 bits, base32.

**Server**
- **Table `emergency_codes`:**
  - columns: `public_id`, `salt`, `hash`, `iterations` (PBKDF2-SHA256, 300k);
  - who created it, `expires_at` and `note`;
  - `used_at`/`used_device_id`/`used_employee_id`/`used_lock_event_id` and `revoked_at`.
- Add a `lock_events.emergency_code_id` column and a `LockStatus.CODE_UNLOCKED` status. Use one migration chain, placed after the O14 and O17 migrations.
- **Admin API** (owner/IT, audited):
  - `POST /api/admin/emergency-codes {count, valid_days, note}` returns the plain codes **once**;
  - `GET` lists them;
  - `POST /{id}/revoke` and `POST /revoke-all`.
- **Agent API:** `POST /api/agent/emergency-codes/used`.
  - It is idempotent and the first use wins.
  - Use on a second device raises an `emergency_code.reused` alert.
  - It closes the open lock and cancels pending requests.
- `evaluate_gap` must not re-lock a gap that a code already covered. This matters for lock reports queued offline before the code was used.
- **Distribution:**
  - `/state` returns `emergency_codes {version, items}` with hashes only;
  - the heartbeat returns `codes_version`;
  - a new `hub.broadcast` sends `codes.updated` on create, use and revoke.

**Agent**
- The service stores the code list DPAPI-protected in `agent.db`. It is **never** put in the pipe `StatusMessage`, which user processes can read.
- `LockForm` gets an "Emergency code" box that works in every phase, including the offline "Checking" phase. It sends a new pipe message `unlock.code` (accepted from the tray role only). The tray never verifies codes.
- A new `EmergencyCodes` class in the service:
  - verifies with `FixedTimeEquals`;
  - limits attempts (5 tries, then exponential back-off, saved to disk);
  - marks the code used **before** unlocking, in a `used_codes` table;
  - calls `AgentRuntime.EmergencyUnlock`.
- `UploadWorker` sends the "code used" report before any lock report.

**Dashboard**
- New page `pages/UnlockCodes.tsx`, modelled on `Devices.tsx`, with a nav entry after "Unlock requests" and a new `can.unlockCodes` permission.
- A modal shows the codes once and can be printed (`window.print()` and the `no-print` class).
- A table lists every code with its status (unused, used, revoked, expired) and who used it, where and when.
- A revoke button opens a confirm modal.

**Known limit:** two laptops that are both offline can each accept the same code before they sync. Expiry and the reuse alert reduce this.

## Phase 6: operations (about 2–3 days)

- **O21 (S–M):** a nightly `pg_dump -Fc` service in compose that keeps 14 copies. Copy them and `/data/screenshots` off the server. Back up the screenshot key separately and write down a restore drill.
- **O14 (S):** a migration with `ix_activity_ended`, `ix_screenshots_taken`, a partial `ix_alerts_open (type, device_id) WHERE resolved_at IS NULL` and `ix_alerts_resolved`. Use `CONCURRENTLY`.
- **O15 (M):** apply each department's effective retention. Purge `crm_events`, `work_sessions`, `breaks`, `lock_events`, `unlock_requests`, `daily_summaries` and `enroll_tokens`.
- **O20 (S):** give nginx a fixed IP and set `FORWARDED_ALLOW_IPS` to it instead of `'*'`.
- **O24 (S):** `ConfigIn.base_version`. The server re-reads the config from disk and returns 409 if the version changed. The client keeps the user's text and offers "reload / view theirs".

**Do O21 (backups) right away, alongside Phase 0.** It needs no code change and protects everything else.

---

## Decisions needed before starting

1. **Productive % formula.** Options:
   - `productive ÷ worked (CRM)`: idle and time with no activity lower the score.
   - `productive ÷ (worked − neutral)`.
   - `productive ÷ (productive + unproductive)`.

   The list says "productive ÷ worked, neutral not counted", which fits the second option. Please confirm.
2. **Retention** for attendance, lock history and summaries (O15). How many days?
3. **RDP (O8).** When someone is logged in over RDP and at the console, whose activity counts?
4. **Emergency codes.**
   - Who can create them: owner and IT only, or HR too?
   - Default expiry, for example 30 days.
   - How many codes per batch.
5. **Blocking user-level native hosts (O4).** This also breaks password-manager browser helpers. Is that OK?
6. **The CRM domain** to add to the productive rules.

## Order and timeline (one developer)

| Week | Work |
|---|---|
| 1 | Phase 0 + O21 backups, then start Phase 1 |
| 2 | Finish Phase 1, then Phase 3 (M14) |
| 3 | Phase 2 (tray model) |
| 4 | Phase 4 (productivity) |
| 5–6 | Phase 5 (emergency codes), Phase 6 |

Ship after each phase. Release the agent as a new installer version, and test locking on a real laptop at the end of Phases 0, 2, 3 and 5.
