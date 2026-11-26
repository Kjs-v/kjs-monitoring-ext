# Admin dashboard (React)

React 19 + Vite + TypeScript + Tailwind + Recharts. It talks only to `/api/admin/*` on the same server.

| Page | Who | What |
|---|---|---|
| Live status | all | Every employee: Working / Break / Locked / Off duty / **Offline** (should be working but the laptop isn't reporting). Search, department filter, refreshes every 15 s |
| Employee day | all | Working / active / idle time, productive %, unaccounted time, locks, colour-coded timeline, top apps and sites, activity list, print to PDF |
| Screenshots (on the employee page) | owner, HR, IT | Thumbnails and a full-size viewer (← → Esc). Every view is written to the audit log |
| Unlock requests | all (managers: own team) | Pending list with reason and closed time, approve or reject with a comment (the comment is shown on the laptop), history. Badge in the menu |
| Alerts | all | Laptop offline, tampering suspected, CRM sync failing, escalations; resolve |
| Reports | all | One employee over up to 92 days: totals, chart per day, table, **Excel (CSV)** export, print to PDF |
| Laptops & enrollment | owner, HR, IT | Create a one-time enrollment token and copy the install command, revoke a laptop |
| Settings | owner, IT | Edit `monitoring.yaml` in the browser: validate, then save and apply (laptops update within seconds), and see the effective config for one employee |
| Audit log | owner, HR | Sign-ins, screenshot views, decisions, config changes; CSV export |

Admins sign in with email and password (`python -m app.cli create-admin`), or come straight from the CRM through SSO (`/api/crm/sso` → `#/sso?token=…`).

## Develop

```powershell
cd dashboard
npm install
npm run dev        # http://localhost:5173, proxies /api to http://127.0.0.1:8000 (set API_URL to change)
npm test           # 8 tests (formatting, timeline layout, CSV)
```

## Deploy

```powershell
npm run build                                   # -> dist/
# copy dist/* to deploy/www/ on the server; nginx serves it at https://<server>/
```
