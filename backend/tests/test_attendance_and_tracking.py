import io
from datetime import timedelta
from zoneinfo import ZoneInfo

from PIL import Image
from sqlalchemy import func, select

from app.models import ActivityEvent, Screenshot
from app.services.realtime import hub
from tests.conftest import ago, crm_event, enroll, make_admin, now, seed_people


async def _state(client, dev):
    r = await client.get("/api/agent/state", headers=dev)
    assert r.status_code == 200, r.text
    return r.json()["state"]


def _webp(color=(10, 120, 200), size=(800, 450)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="WEBP", quality=70)
    return buf.getvalue()


async def test_state_follows_crm_attendance(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, reg = await enroll(app_client, owner)
    assert reg["state"] == "OFF_DUTY"

    class FakeConn:
        device_id = reg["device_id"]
        sent: list = []

        async def send_json(self, data):
            self.sent.append(data)

    conn = FakeConn()
    hub.register(conn)

    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    assert await _state(app_client, dev) == "WORKING"
    await crm_event(app_client, "EMP-1", "break_start", ago(1), break_type="lunch")
    assert await _state(app_client, dev) == "BREAK"
    await crm_event(app_client, "EMP-1", "break_end")
    assert await _state(app_client, dev) == "WORKING"
    await crm_event(app_client, "EMP-1", "punch_out")
    assert await _state(app_client, dev) == "OFF_DUTY"
    assert [m["state"] for m in conn.sent if m["type"] == "state.changed"] == ["WORKING", "BREAK", "WORKING", "OFF_DUTY"]


async def test_duplicate_crm_events_are_ignored(app_client, db):
    await seed_people(app_client)
    fake = app_client.fake_crm
    ev = fake.add("EMP-1", "punch_in", ago(30))
    fake.events.append(ev)  # CRM sends the same event twice
    r = await app_client.post("/api/crm/attendance/sync-now", headers={"X-Api-Key": "test-crm-key"})
    assert r.status_code == 200
    from app.models import WorkSession

    assert await db.scalar(select(func.count()).select_from(WorkSession)) == 1


async def test_events_clipped_to_working_time(app_client, db):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    await crm_event(app_client, "EMP-1", "punch_in", ago(30))
    # One span starts before punch-in: only the working part is kept.
    r = await app_client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [
                {
                    "source": "app",
                    "started_at": ago(40).isoformat(),
                    "ended_at": ago(20).isoformat(),
                    "app_name": "code.exe",
                    "window_title": "x",
                },
                {
                    "source": "web",
                    "started_at": ago(20).isoformat(),
                    "ended_at": ago(10).isoformat(),
                    "domain": "www.youtube.com",
                },
            ]
        },
    )
    assert r.json() == {"received": 2, "stored": 2}
    rows = (await db.scalars(select(ActivityEvent).order_by(ActivityEvent.started_at))).all()
    assert (rows[0].ended_at - rows[0].started_at) <= timedelta(minutes=10, seconds=2)
    assert rows[0].category == "productive"
    assert rows[1].category == "unproductive"


async def test_department_rule_wins(app_client, db):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner, crm_id="EMP-2", hostname="MKT-1")  # Marketing
    await crm_event(app_client, "EMP-2", "punch_in", ago(30))
    await app_client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [
                {"source": "web", "started_at": ago(5).isoformat(), "ended_at": ago(1).isoformat(), "domain": "youtube.com"},
            ]
        },
    )
    row = await db.scalar(select(ActivityEvent))
    assert row.category == "productive"


async def test_late_break_purges_data_captured_during_break(app_client, db):
    """The CRM is polled every 30 s: anything recorded after the real break start is deleted."""
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    await app_client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [
                {"source": "app", "started_at": ago(10).isoformat(), "ended_at": ago(8).isoformat(), "app_name": "excel.exe"},
                {"source": "app", "started_at": ago(2).isoformat(), "ended_at": ago(1).isoformat(), "app_name": "excel.exe"},
            ]
        },
    )
    r = await app_client.post(
        "/api/agent/screenshots",
        headers=dev,
        data={"taken_at": ago(1.5).isoformat(), "monitor_count": "1"},
        files={"file": ("s.webp", _webp(), "image/webp")},
    )
    assert r.json()["stored"] is True
    # Break actually started 3 minutes ago; the poll only notices now.
    await crm_event(app_client, "EMP-1", "break_start", ago(3), break_type="tea")
    rows = (await db.scalars(select(ActivityEvent))).all()
    assert len(rows) == 1 and rows[0].ended_at <= ago(7)
    assert await db.scalar(select(func.count()).select_from(Screenshot)) == 0


async def test_screenshots_only_in_working_time_and_viewable(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)

    r = await app_client.post(
        "/api/agent/screenshots",
        headers=dev,
        data={"taken_at": now().isoformat()},
        files={"file": ("s.webp", _webp(), "image/webp")},
    )
    assert r.json() == {"stored": False, "reason": "outside_working_time"}

    await crm_event(app_client, "EMP-1", "punch_in", ago(30))
    r = await app_client.post(
        "/api/agent/screenshots",
        headers=dev,
        data={"taken_at": now().isoformat(), "monitor_count": "2"},
        files={"file": ("s.png", _webp(size=(3000, 1000)), "image/webp")},
    )
    assert r.json()["stored"] is True

    r = await app_client.post(
        "/api/agent/screenshots",
        headers=dev,
        data={"taken_at": now().isoformat()},
        files={"file": ("s.webp", b"not an image", "image/webp")},
    )
    assert r.status_code == 422

    today = now().astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
    r = await app_client.get("/api/admin/screenshots", params={"employee_id": "EMP-1", "date": today}, headers=owner)
    shots = r.json()["screenshots"]
    assert len(shots) == 1
    img = await app_client.get(shots[0]["full_url"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/webp"
    assert Image.open(io.BytesIO(img.content)).width == 1920  # downscaled to screenshot_max_width
    thumb = await app_client.get(shots[0]["thumb_url"])
    assert Image.open(io.BytesIO(thumb.content)).width == 320
    bad = await app_client.get(shots[0]["full_url"].replace("sig=", "sig=0"))
    assert bad.status_code == 403


async def test_manager_sees_only_own_team(app_client):
    await seed_people(app_client)
    mgr = await make_admin(app_client, role="manager", email="mgr@test.local", crm_employee_id="MGR-1")
    r = await app_client.get("/api/admin/live-status", headers=mgr)
    ids = {e["employee_id"] for e in r.json()["employees"]}
    assert ids == {"EMP-1", "EMP-2"}
    r = await app_client.get("/api/admin/reports/daily", params={"employee_id": "EMP-3", "date": "2026-01-01"}, headers=mgr)
    assert r.status_code == 403


async def test_daily_report(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    await app_client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [
                {"source": "app", "started_at": ago(50).isoformat(), "ended_at": ago(30).isoformat(), "app_name": "code.exe"},
                {"source": "app", "started_at": ago(30).isoformat(), "ended_at": ago(20).isoformat(), "app_name": "chrome.exe"},
                {"source": "web", "started_at": ago(30).isoformat(), "ended_at": ago(20).isoformat(), "domain": "youtube.com"},
                {
                    "source": "app",
                    "started_at": ago(20).isoformat(),
                    "ended_at": ago(15).isoformat(),
                    "app_name": "code.exe",
                    "is_idle": True,
                },
            ]
        },
    )
    today = now().astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
    r = await app_client.get(
        "/api/crm/reports/daily", params={"employee_id": "EMP-1", "date": today}, headers={"X-Api-Key": "test-crm-key"}
    )
    rep = r.json()
    assert rep["active_min"] == 30 and rep["idle_min"] == 5
    assert rep["productive_min"] == 20 and rep["unproductive_min"] == 10  # chrome time categorised by site
    assert rep["productive_pct"] == 66.67
    assert rep["top_sites"][0]["name"] == "youtube.com"
    assert 59 <= rep["worked_min"] <= 61


async def test_crm_api_requires_key(app_client):
    r = await app_client.get("/api/crm/live-status")
    assert r.status_code == 401
