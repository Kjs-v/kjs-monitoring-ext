# Testing

> Last full run: 2026-11-27. All suites green.

| Suite | Where | Command | Result |
|---|---|---|---|
| Backend unit/integration | `backend/tests` | `.venv\Scripts\python -m pytest -q` | **39 passed** |
| Windows agent | `agent-windows/tests` | `dotnet test MonitorAgent.slnx` | **37 passed** |
| Browser extension | `browser-extension/test` | `npm test` | **9 passed** |
| Dashboard unit | `dashboard/src/**/*.test.ts` | `npm test` | **8 passed** |
| Dashboard in a real browser (Playwright) | `dashboard/e2e` | `npm run e2e` | **11 passed** |
| Stress test (200 laptops) | `backend/loadtest/stress.py` | see below | **0 errors** |

## Browser tests (Playwright, Chromium)

`npm run e2e` (in `dashboard/`) starts everything itself:
- **Backend:** `e2e/backend_server.py` creates a temporary database and a fake CRM. It seeds 6 employees, 5 laptops, activity, screenshots, 2 locked laptops with pending requests, and 1 employee on break.
- **Dashboard:** the Vite dev server, pointed at that backend.

It then drives Chromium through:

- Sign-in (wrong password refused), sign-out, protected pages, invalid CRM SSO link.
- Live status: counts, states (Working / Break / Locked), search, status filter, no console errors.
- Employee day: KPIs, timeline, top apps and sites, screenshots really load through signed URLs, viewer (← → Esc), activity list, empty day.
- Unlock requests:
  - Reject needs a comment.
  - Reject keeps the laptop locked.
  - Approve unlocks it, and Live status shows the change.
  - The history tabs list both decisions.
- Reports: chart, 7-day table, Excel (CSV) download with the right rows.
- Enrollment token and install command, revoking a laptop.
- Config editor: an invalid setting is refused; a valid change is saved and shows in the per-employee effective config; then it's restored.
- Alerts and audit log (screenshot views and config changes are recorded).
- Manager:
  - Sees only their own team; no laptops, settings or audit pages.
  - Direct URLs redirect.
  - No screenshots.
  - Another team's employee is refused.

Screenshots of every page are saved in `dashboard/test-results/pages/`, and the HTML report in `dashboard/playwright-report/`.

## Stress test

```powershell
# a dev backend (fake CRM) must be running, e.g. on :8766, with an owner admin
backend\.venv\Scripts\python backend\loadtest\stress.py --base-url http://127.0.0.1:8766 --agents 200 `
  --duration 180 --speedup 8 --admin-email <admin> --admin-password <password> --config-path <server monitoring.yaml>
```

Each simulated laptop does what the real agent does: enroll, keep a WebSocket open with pings, and send heartbeats, activity batches and ~380 KB screenshots. 10% of them report a 40-minute lock and send an unlock request. At the same time:
- 5 dashboard users load live status, reports, timelines and unlock requests.
- CRM break events arrive every second.
- `monitoring.yaml` is edited halfway through, to measure how fast the change reaches all laptops.

**Setup:** one uvicorn worker with SQLite on a 12-core Windows dev PC. Production runs 4 workers on PostgreSQL, so real numbers should be better.

| Run | Requests | Errors | WebSockets | Config change reached | Heartbeat p50 / p95 | Activity p50 / p95 | Screenshot p50 / p95 |
|---|---|---|---|---|---|---|---|
| 200 laptops, **production speed**, 150 s | 1,938 | **0** | 200/200, 0 failures | – | 28 / 150 ms | 40 / 272 ms | 484 / 797 ms |
| 200 laptops, **8× production speed**, 180 s | 6,870 | **0** | 200/200, 0 failures | 200/200 within 7 s | 79 / 975 ms | 139 / 950 ms | 862 / 2,808 ms |
| Registration burst: 200 laptops at once | 200 | **0** | – | – | 200 enrolled in ~4–5 s | | |

Server memory stayed around 150 MB.

### Problems the stress test found (all fixed)

| Problem | Effect before the fix | Fix |
|---|---|---|
| Screenshot conversion (decode → resize → WebP → encrypt, ~0.3 s CPU) ran on the request loop | At 8×: p50 ~10 s, 2% errors, 547 WebSocket failures, config change reached only 67/200 laptops | Runs in a worker thread, at most 2 at a time per worker |
| Two requests building the same daily report at once | Occasional 500 (duplicate key) | Atomic upsert |
| Scheduled CRM poll and on-demand poll (lock check) storing the same CRM event at once | Poll job failed (duplicate key) | Atomic insert-or-skip; only the winner applies the event |
| PostgreSQL connections: 4 workers × 20 + scheduler > `max_connections=60` | Would refuse connections under load in production | Pool 8 + 8 per process, `max_connections=120` |

### Known slow spot (not an error)

`GET /api/admin/unlock-requests` loads each request's lock, laptop and employee one by one. That's about 0.5 s with 400 laptops in the database. If the list grows, it should be rewritten as a single joined query.

## Code review fixes (2026-11-27)

These came from a full-project review; regression tests are in `backend/tests/test_review_fixes.py` and `agent-windows/tests`.

| # | Issue | Fix |
|---|---|---|
| 1 | Approving an old lock released a newer open lock on the same laptop | Laptop stays LOCKED while any other lock is open |
| 2 | A user program could impersonate the agent service on the local pipe | Tray/native host verify the pipe server's PID is the `MonitorAgent` service (via the Service Control Manager); users can no longer create pipe instances; first instance is exclusive |
| 3 | Retried activity uploads were stored twice (double-counted time) | Duplicate spans are skipped |
| 4 | CRM SSO tokens without `exp` never expired | `exp`, `iat` and `sub` are required; lifetime is at most 5 min |
| 5 | One enrollment token could register several laptops if used at the same moment | Token is burned with an atomic conditional update |
| 6 | Managers could miss their team's unlock requests when the org had more than 500 | Visibility filter applied in SQL before the limit |
| 7 | Future-dated screenshots silenced the "no screenshots" tamper alert | `taken_at` more than 5 min in the future is rejected |
| 8 | Revoked laptop kept its WebSocket | Closed at the next periodic check (within ~2 min) |
| 9 | Audit IP could be forged with `X-Forwarded-For` | Uses the address set by uvicorn's proxy handling (nginx only) |
| 10 | Screenshot upload read the whole body before the size check | Reads at most limit + 1 bytes and returns 413 |

## NUL in text (2026-12-04)

Postgres can't hold a NUL (`\x00`) in text: a query with one fails with `invalid byte sequence for encoding "UTF8": 0x00`,
which was a 500. SQLite (the tests) stores it, so the tests never saw it. `tests/conftest.py` now makes the test database
refuse a NUL the same way (`_refuse_nul`), so any NUL that reaches the database fails a test.

| Issue | Fix |
|---|---|
| An employee id with a NUL (`?employee_id=EMP-1%00`) gave a logged-in admin, or the CRM, a 500 on 15 routes (timeline, open items, screenshots, reports, effective config, person day, unlock requests' `manager_id`, enroll tokens) | `employee_by_crm_id` answers 404 "employee not found" without asking the database, and doesn't repeat the id. `tests/test_nul_ids.py`: 15 cases failed before the fix. Checked on a real Postgres 16: 500 before, 404 after |

Still open (found by a probe, a separate fix): a NUL in the login email (no login needed), in agent texts (hostname,
agent version, activity app name / title / domain, unlock reason text), in an unlock decision's comment, and in the CRM's
employee and attendance pushes still reaches the database.
