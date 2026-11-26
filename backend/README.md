# Monitoring backend (FastAPI)

API, WebSocket hub, scheduler and CRM integration. Design: [../docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md).

## Run locally (Windows, no Docker needed)

Uses SQLite, the fake CRM and runs scheduled jobs inside the API process.

```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements-dev.txt
.venv\Scripts\python -m app.cli init-db
.venv\Scripts\python -m app.cli create-admin --email you@company.com --name "You" --role owner
.venv\Scripts\python -m uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000/api/docs.

### Try it with the fake CRM

```powershell
# employees
curl -X POST localhost:8000/api/dev/crm/employees -H "content-type: application/json" `
  -d '[{"employee_id":"EMP-1","name":"Asha","department":"Engineering","manager_id":"MGR-1"},{"employee_id":"MGR-1","name":"Manager"}]'
# punch in / break / punch out
curl -X POST localhost:8000/api/dev/crm/events -H "content-type: application/json" -d '{"employee_id":"EMP-1","event":"punch_in"}'
curl -X POST localhost:8000/api/dev/crm/events -H "content-type: application/json" -d '{"employee_id":"EMP-1","event":"break_start","break_type":"lunch"}'
```

Then log in (`POST /api/admin/auth/login`), create an enrollment token (`POST /api/admin/enroll-tokens`) and register a device (`POST /api/agent/register`).

## Change behaviour: `config/monitoring.yaml`

Everything the system does (screenshot interval, idle time, lock threshold, unlock reasons, CRM poll interval, retention, productivity rules, per-department / per-employee overrides) is in **`config/monitoring.yaml`**.

- Edit and save the file → applied within ~5 s, pushed to every connected laptop. No restart.
- Or use the API: `GET/PUT /api/admin/config`, `POST /api/admin/config/validate`.
- Invalid edits are rejected; the last valid config keeps running (`/api/health` shows the error).
- Check a file: `python -m app.cli check-config`.

Secrets and infrastructure are in `.env` (see `../deploy/.env.example`).

## Tests

```powershell
.venv\Scripts\python -m pytest -q
.venv\Scripts\ruff check app tests
```

## Production

See `../deploy/docker-compose.yml`. The API container runs `alembic upgrade head` on start; the `scheduler` container runs `python -m app.scheduler` (exactly one instance). With `ENV=prod` the app refuses to start on default secrets, the fake CRM or SQLite.

New migration after changing `app/models.py`:

```powershell
.venv\Scripts\alembic revision --autogenerate -m "describe change"
```
