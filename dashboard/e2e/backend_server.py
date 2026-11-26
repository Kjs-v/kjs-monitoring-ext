"""Backend for the Playwright tests: fresh SQLite DB + fake CRM, seeded with demo data, then served on PORT.

Run with the backend's virtualenv from the backend folder (playwright.config.ts does this):
    ..\\backend\\.venv\\Scripts\\python ..\\dashboard\\e2e\\backend_server.py
The port only opens after seeding, so "server ready" means "data ready".
"""

import asyncio
import io
import os
import random
import shutil
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

PORT = int(os.environ.get("E2E_API_PORT", "8790"))
OWNER = ("owner@e2e.test", "e2e-owner-password")
MANAGER = ("manager@e2e.test", "e2e-manager-password")

work = Path(tempfile.mkdtemp(prefix="monitor-e2e-"))
backend = Path(__file__).resolve().parents[2] / "backend"
shutil.copy(backend / "config" / "monitoring.yaml", work / "monitoring.yaml")
os.environ.update(
    ENV="dev",
    CRM_MODE="fake",
    DATABASE_URL=f"sqlite+aiosqlite:///{(work / 'e2e.db').as_posix()}",
    SCREENSHOT_DIR=str(work / "shots"),
    CONFIG_PATH=str(work / "monitoring.yaml"),
    PUBLIC_URL=f"http://127.0.0.1:{PORT}",
    RUN_SCHEDULER_IN_API="false",
)
sys.path.insert(0, str(backend))

import httpx  # noqa: E402
import uvicorn  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402

from app.cli import create_admin  # noqa: E402
from app.core.db import create_all  # noqa: E402
from app.main import app  # noqa: E402

PEOPLE = [
    ("MGR-1", "Meera Manager", "Engineering", None),
    ("EMP-1", "Priya Sharma", "Engineering", "MGR-1"),
    ("EMP-2", "Rahul Verma", "Marketing", "MGR-1"),
    ("EMP-3", "Anita Desai", "Sales", "MGR-1"),
    ("EMP-4", "Karan Mehta", "Engineering", "MGR-1"),
    ("EMP-5", "Other Team", "Finance", None),
]
APPS = [("code.exe", "monitor - Visual Studio Code"), ("chrome.exe", "Jira board"), ("teams.exe", "Standup"),
        ("excel.exe", "Q4 forecast.xlsx"), ("chrome.exe", "YouTube"), ("outlook.exe", "Inbox")]
SITES = ["github.com", "atlassian.net", "youtube.com", "docs.google.com"]


async def seed() -> None:
    await create_all()
    await create_admin(OWNER[0], "Olivia Owner", "owner", OWNER[1], None)
    now = datetime.now(UTC)
    rnd = random.Random(7)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://e2e") as c:
        r = await c.post("/api/dev/crm/employees", json=[
            {"employee_id": i, "name": n, "department": d, "manager_id": m} for i, n, d, m in PEOPLE])
        r.raise_for_status()
        await create_admin(MANAGER[0], "Meera Manager", "manager", MANAGER[1], "MGR-1")
        tok = (await c.post("/api/admin/auth/login", json={"email": OWNER[0], "password": OWNER[1]})).json()["access_token"]
        adm = {"Authorization": f"Bearer {tok}"}
        for idx, (eid, name, _dept, _m) in enumerate(PEOPLE[1:]):
            start = now - timedelta(hours=3, minutes=idx * 7)
            (await c.post("/api/dev/crm/events", json={"employee_id": eid, "event": "punch_in", "at": start.isoformat()})).raise_for_status()
            et = (await c.post("/api/admin/enroll-tokens", headers=adm, json={"crm_employee_id": eid})).json()
            reg = (await c.post("/api/agent/register", json={"enroll_token": et["enroll_token"], "hostname": f"LAPTOP-{eid}",
                                                             "agent_version": "0.1.0"})).json()
            dev = {"Authorization": f"Device {reg['device_token']}"}
            events, t = [], start + timedelta(minutes=2)
            while t < now - timedelta(minutes=2):
                app_name, title = rnd.choice(APPS)
                end = min(t + timedelta(minutes=rnd.randint(3, 15)), now - timedelta(minutes=2))
                idle = rnd.random() < 0.1
                events.append({"source": "app", "started_at": t.isoformat(), "ended_at": end.isoformat(),
                               "app_name": app_name, "window_title": title, "is_idle": idle})
                if app_name == "chrome.exe" and not idle:
                    events.append({"source": "web", "started_at": t.isoformat(), "ended_at": end.isoformat(),
                                   "domain": rnd.choice(SITES), "window_title": title})
                t = end
            (await c.post("/api/agent/events", headers=dev, json={"events": events})).raise_for_status()
            for k in range(3):
                img = Image.new("RGB", (1280, 720), (40 + idx * 35, 70, 120 + k * 30))
                ImageDraw.Draw(img).text((40, 40), f"{name} - screen {k + 1}", fill=(255, 255, 255))
                buf = io.BytesIO()
                img.save(buf, "JPEG", quality=70)
                (await c.post("/api/agent/screenshots", headers=dev,
                              data={"taken_at": (now - timedelta(minutes=20 + 35 * k)).isoformat(), "monitor_count": "1"},
                              files={"file": ("s.jpg", buf.getvalue(), "image/jpeg")})).raise_for_status()
            if eid in ("EMP-2", "EMP-4"):  # two locked laptops with pending requests
                d = (await c.post("/api/agent/lock-events", headers=dev, json={
                    "closed_at": (now - timedelta(minutes=80 - idx)).isoformat(),
                    "reopened_at": (now - timedelta(minutes=40)).isoformat()})).json()
                assert d["action"] == "lock", d
                (await c.post("/api/agent/unlock-requests", headers=dev, json={
                    "lock_event_id": d["lock_event_id"], "reason_code": "client_visit",
                    "reason_text": f"{name} visited a client"})).raise_for_status()
            if eid == "EMP-3":
                (await c.post("/api/dev/crm/events", json={"employee_id": eid, "event": "break_start", "break_type": "lunch"})).raise_for_status()
    print(f"seeded; data in {work}", flush=True)


async def main() -> None:
    await seed()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", lifespan="off"))
    try:
        await server.serve()
    finally:
        shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
