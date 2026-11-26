# Employee Monitoring System

Monitoring for company-owned Windows laptops, integrated with the company CRM.

- Runs **only during working time** (punched in on the CRM, not on a break)
- Screenshot every **10 minutes**, app and website tracking, idle detection
- Incognito / InPrivate / guest browsing **disabled by policy**
- Laptop closed for **20+ minutes of working time → locked until an admin approves** (dashboard or CRM)
- Live status, reports and approvals shown **inside the CRM**
- **One central config file** (`backend/config/monitoring.yaml`) controls all behaviour; edits apply live to every laptop

## Status

| Part | Status |
|---|---|
| Backend (`backend/`) | Built — API, WebSocket, scheduler, CRM polling, lock & approvals, config system, 29 tests. See [backend/README.md](backend/README.md) |
| Windows agent (`agent-windows/`) | Built — service, tray app, lock screen, native host, installer scripts, 35 tests, end-to-end tested against the backend. See [agent-windows/README.md](agent-windows/README.md) |
| Browser extension (`browser-extension/`) + policies (`deploy/policies/`) | Built — MV3 extension, 9 tests, end-to-end tested through the native host; incognito/InPrivate off by policy. See [browser-extension/README.md](browser-extension/README.md) |
| Dashboard (`dashboard/`) | Built — live status, employee day + screenshots, unlock approvals, alerts, reports with Excel/PDF export, enrollment, config editor, audit log; 8 tests. See [dashboard/README.md](dashboard/README.md) |

## Documents

| File | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | System architecture, components, flows, database schema, API, security, capacity |
| [docs/PLAN.md](docs/PLAN.md) | Phases, task checklists, milestones, testing, risks, first-week steps |
| [docs/TESTING.md](docs/TESTING.md) | Test suites, Playwright browser tests, stress-test results, code-review fixes |

## Tech stack

| Part | Technology |
|---|---|
| Windows agent | C# .NET 10 LTS (Windows service + tray app), SQLite, self-contained build + PowerShell installer |
| Browser extension | Manifest V3, TypeScript (Chrome + Edge) |
| Backend | Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Redis pub/sub, scheduler process |
| Database | PostgreSQL 16 |
| Dashboard | React 19, Vite, TypeScript, Tailwind 4, Recharts |
| Hosting | Docker Compose on a KVM 2 VPS, Nginx + Let's Encrypt |
| CRM integration | Polling every 30 s; CRM pages call the monitoring API |

## Repository layout

```
backend/            FastAPI API, WebSocket hub, scheduler
dashboard/          React admin dashboard
agent-windows/      .NET 10 Windows agent + installer scripts
browser-extension/  Chrome/Edge MV3 extension
deploy/             docker-compose, nginx, browser policies, backups
docs/               architecture, plan, policy
```
