# Update to 0.2.0: always-on idle lock, open apps and tabs, screenshots per monitor

Everything new is off until it is switched on (step 5). Do the steps in order.

## 1. Before

1. Back up: the monitoring database (`docker compose exec -T postgres pg_dump -U monitoring monitoring | gzip > monitoring-before-0.2.0.sql.gz`)
   and `deploy/config/monitoring.yaml`. Check that the dump is not empty (`gzip -t`, and its size).

2. Free disk: `df -h /data`. One picture per monitor every 10 minutes is about 22 GB for 200 laptops and 15 days, per
   monitor; for 20 laptops with two monitors about 4 to 5 GB.

3. Screenshots older than 15 days: if `screenshots_days` is missing in `deploy/config/monitoring.yaml`, the update makes it
   15 and older pictures are deleted for good within 6 hours. To keep 30 for now, write `screenshots_days: 30` there first.
   If it says 30 already, it stays 30 until you change it.

4. At least two people who can approve an unlock, also after hours.

5. Employees were told: every open tab and program is listed during working time, and the laptop locks after 15 minutes
   without mouse or keyboard, on breaks too.

## 2. Server

1. In the monitoring folder on the server: `git pull`, then `cd deploy && docker compose up -d --build`. The migrations
   (`b7d2f4a91c08`, `c93e5d10ab47`) run by themselves when the API starts.

2. Dashboard: `cd ../dashboard && npm ci && npm run build`, copy `dist/*` to `deploy/www/`.

3. Check: `docker compose exec api alembic current` shows `c93e5d10ab47`; `https://monitor.kjsindia.com/api/health` answers;
   a laptop with the old agent still shows as online.

4. CRM: merge and deploy its own part (Employee Monitoring > One employee) the usual way. No migration.

## 3. Package (once, on a PC with the .NET 10 SDK)

1. From the merged `main`: `powershell -ExecutionPolicy Bypass -File agent-windows\install\build.ps1`. It runs the tests and
   makes `agent-windows\dist\MonitorAgent`.

2. Extension: `cd browser-extension`, `npm ci`, `npm test`, `npm run build`. It makes `dist`.

3. Copy both folders to a USB stick or a network share.

## 4. Each laptop (about 10 minutes; one test laptop first, for a day)

1. As Administrator, in the copied `MonitorAgent` folder:
   `powershell -ExecutionPolicy Bypass -File install.ps1 -ServerUrl "https://monitor.kjsindia.com"`
   No token: the laptop keeps its own. The browser connection of the extension stays as it is.

2. Extension loaded by hand: replace the files in the SAME folder it was loaded from, then press Reload in
   `chrome://extensions` (and `edge://extensions`). Another folder changes its id and it can't reach the agent any more.

3. Check: Laptops & enrollment shows 0.2.0; the extension shows 0.3.0 and "recorded"; the tray icon is there.

## 5. Switch on (dashboard > Config; one employee first, under `overrides.employees`)

1. Open apps and tabs: `tracking.open_items_enabled: true`, `tracking.background_programs: true`, and for links
   `tracking.record_links: true` (never the part after `?` or `#`).

2. Screenshots: `tracking.screenshot_per_monitor: true`.

3. The lock, last: `lock.idle_lock_min: 15`, `lock.idle_lock_always: true`, `lock.release_on_punch_out: false`, and
   `lock.idle_message` without "during working time".

## 6. Test day, on the test laptop

1. Locks after 15 minutes with a video playing, on a break and off duty; opens only after an admin approves.

2. Stays locked after a restart. Does not lock again right after the approval.

3. Locks without network too, and opens once it is back and an admin approves.

4. Sleep for an hour off duty: waking up does not lock at once.

5. Two standard Windows users: sign in as both, switch to the second and keep typing for 20 minutes. It must NOT lock.
   If it does, switch `idle_lock_always` off and report it (known open question of the lock).

6. Open apps and tabs lists every window and tab, also a video in the background with its sound time. Work hours are the
   same as before.

7. One readable picture per monitor.

8. Remove the test laptop in the dashboard: it must not stay locked. Enroll it again: nothing old appears.

## 7. Going back

1. Switch the feature off in Config: no reinstall. `lock.enabled: false` stops every lock; laptops locked already still need
   an approval.

2. Server back to the old version: first remove from `monitoring.yaml` all new names (`idle_lock_always`, `open_items_*`,
   `background_programs`, `other_browsers`, `extension_silent_min`, `screenshot_per_monitor`), or the old server refuses the
   file. Then `docker compose exec api alembic downgrade a41c7d20e9b3` (deletes the open items), then deploy the old code.

3. Agent: run the old package's `install.ps1` the same way.

## 8. Other browsers

1. `browser.other` alerts when Firefox, Brave, Opera, Vivaldi, Tor or DuckDuckGo is open. It does not block them.

2. Blocking: standard-user accounts everywhere; AppLocker or App Control needs a Windows edition and management that have it
   (Windows Home has no tools for it).
