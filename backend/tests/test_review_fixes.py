"""Regression tests for the code-review findings (2026-11-27)."""

import asyncio
import io
import time
from datetime import timedelta

import jwt
from PIL import Image
from sqlalchemy import func, select

from app.core.db import utcnow
from app.core.settings import get_settings
from app.models import ActivityEvent, Device, LockEvent
from tests.conftest import ago, crm_event, enroll, make_admin, now, seed_people


async def _setup(client, punch_in_minutes_ago=180):
    await seed_people(client)
    owner = await make_admin(client)
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(punch_in_minutes_ago))
    return owner, dev, reg


async def _gap(client, dev, closed_ago, reopened_ago):
    r = await client.post(
        "/api/agent/lock-events",
        headers=dev,
        json={"closed_at": ago(closed_ago).isoformat(), "reopened_at": ago(reopened_ago).isoformat()},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def test_retried_activity_upload_is_not_double_counted(app_client, db):
    _, dev, reg = await _setup(app_client)
    batch = {
        "events": [
            {"source": "app", "started_at": ago(30).isoformat(), "ended_at": ago(20).isoformat(), "app_name": "code.exe"},
            {"source": "web", "started_at": ago(20).isoformat(), "ended_at": ago(10).isoformat(), "domain": "GitHub.com"},
        ]
    }
    first = await app_client.post("/api/agent/events", headers=dev, json=batch)
    retry = await app_client.post("/api/agent/events", headers=dev, json=batch)
    assert first.json()["stored"] == 2
    assert retry.json()["stored"] == 0
    n = await db.scalar(select(func.count()).select_from(ActivityEvent).where(ActivityEvent.device_id == reg["device_id"]))
    assert n == 2


async def test_approving_old_lock_keeps_newer_open_lock(app_client):
    owner, dev, _ = await _setup(app_client)
    a = await _gap(app_client, dev, 120, 90)  # lock A
    req_a = (
        await app_client.post(
            "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": a["lock_event_id"], "reason_code": "meeting"}
        )
    ).json()
    await app_client.post(
        f"/api/admin/unlock-requests/{req_a['unlock_request_id']}/decision", headers=owner, json={"decision": "rejected"}
    )
    b = await _gap(app_client, dev, 60, 25)  # lock B, no overlap with A
    assert b["action"] == "lock" and b["lock_event_id"] != a["lock_event_id"]
    req_a2 = (
        await app_client.post(
            "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": a["lock_event_id"], "reason_code": "meeting"}
        )
    ).json()
    r = await app_client.post(
        f"/api/admin/unlock-requests/{req_a2['unlock_request_id']}/decision", headers=owner, json={"decision": "approved"}
    )
    assert r.status_code == 200
    st = (await app_client.get("/api/agent/state", headers=dev)).json()
    assert st["state"] == "LOCKED"
    assert st["lock_event_id"] == b["lock_event_id"]


async def test_enrollment_token_works_once_even_when_used_concurrently(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    tok = (await app_client.post("/api/admin/enroll-tokens", json={"crm_employee_id": "EMP-1"}, headers=owner)).json()
    body = {"enroll_token": tok["enroll_token"], "hostname": "X"}
    results = await asyncio.gather(*[app_client.post("/api/agent/register", json=body) for _ in range(5)])
    assert sorted(r.status_code for r in results) == [200, 401, 401, 401, 401]


async def test_sso_requires_short_lived_token(app_client):
    await seed_people(app_client)
    await make_admin(app_client, role="manager", email="mgr@test.local", crm_employee_id="MGR-1")
    secret = get_settings().crm_sso_secret
    t = int(time.time())

    def url(claims):
        return f"/api/crm/sso?token={jwt.encode(claims, secret, algorithm='HS256')}"

    assert (await app_client.get(url({"sub": "MGR-1"}))).status_code == 401  # no exp: would never expire
    assert (await app_client.get(url({"sub": "MGR-1", "iat": t, "exp": t + 86400}))).status_code == 401  # too long
    assert (await app_client.get(url({"sub": "MGR-1", "iat": t - 600, "exp": t - 300}))).status_code == 401  # expired
    ok = await app_client.get(url({"sub": "MGR-1", "iat": t, "exp": t + 120}))
    assert ok.status_code == 302 and "#/sso?token=" in ok.headers["location"]


async def test_future_dated_screenshot_rejected_and_oversize_refused(app_client):
    _, dev, _ = await _setup(app_client)
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), "white").save(buf, "JPEG")
    files = {"file": ("s.jpg", buf.getvalue(), "image/jpeg")}
    future = (now() + timedelta(days=7)).isoformat()
    r = await app_client.post("/api/agent/screenshots", headers=dev, data={"taken_at": future}, files=files)
    assert r.status_code == 422 and "future" in r.text
    big = {"file": ("s.jpg", b"\xff" * (get_settings().max_screenshot_bytes + 10), "image/jpeg")}
    r = await app_client.post("/api/agent/screenshots", headers=dev, data={"taken_at": ago(1).isoformat()}, files=big)
    assert r.status_code == 413


async def test_manager_sees_own_team_requests_beyond_org_limit(app_client, db):
    """The visibility filter runs in SQL, so other teams' requests cannot push a manager's out of the 500-row page."""
    owner, dev, _ = await _setup(app_client)
    d = await _gap(app_client, dev, 60, 25)
    await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
    )
    mgr = await make_admin(app_client, role="manager", email="mgr@test.local", crm_employee_id="MGR-1")
    other = await make_admin(app_client, role="manager", email="other@test.local", crm_employee_id="EMP-3")
    mine = (await app_client.get("/api/admin/unlock-requests", headers=mgr)).json()["requests"]
    theirs = (await app_client.get("/api/admin/unlock-requests", headers=other)).json()["requests"]
    assert [r["employee_id"] for r in mine] == ["EMP-1"]
    assert theirs == []


async def test_audit_ip_ignores_spoofed_forwarded_for(app_client, db):
    await seed_people(app_client)
    await make_admin(app_client)
    from app.models import AuditLog

    await app_client.post(
        "/api/admin/auth/login",
        json={"email": "owner@test.local", "password": "correct-horse-1"},
        headers={"X-Forwarded-For": "6.6.6.6"},
    )
    ips = (await db.scalars(select(AuditLog.ip).where(AuditLog.action == "login"))).all()
    assert "6.6.6.6" not in ips


async def test_revoked_device_rejected_everywhere(app_client, db):
    owner, dev, reg = await _setup(app_client)
    await app_client.post(f"/api/admin/devices/{reg['device_id']}/revoke", headers=owner)
    assert (await app_client.get("/api/agent/state", headers=dev)).status_code == 401
    d = await db.get(Device, reg["device_id"])
    assert d.revoked_at is not None and d.revoked_at <= utcnow()
    assert await db.scalar(select(func.count()).select_from(LockEvent)) == 0


async def test_concurrent_daily_reports_for_same_day_do_not_fail(app_client):
    """Stress test found: two simultaneous report requests raced on the daily_summaries primary key."""
    owner, dev, _ = await _setup(app_client)
    await app_client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [{"source": "app", "started_at": ago(30).isoformat(), "ended_at": ago(5).isoformat(), "app_name": "x.exe"}]
        },
    )
    day = now().astimezone(get_settings_tz()).date().isoformat()
    rs = await asyncio.gather(
        *[
            app_client.get("/api/admin/reports/daily", headers=owner, params={"employee_id": "EMP-1", "date": day})
            for _ in range(8)
        ]
    )
    assert [r.status_code for r in rs] == [200] * 8


def get_settings_tz():
    from app.core.runtime_config import get_runtime_config

    return get_runtime_config().config.tz


async def test_same_crm_event_applied_once_by_concurrent_polls(app_client, db):
    """Stress test found: scheduled poll + on-demand poll raced on crm_events.crm_event_id."""
    from app.core import db as dbmod
    from app.models import CrmEvent, WorkSession
    from app.services.crm_sync import apply_changes

    await seed_people(app_client)
    app_client.fake_crm.add("EMP-1", "punch_in", ago(30))
    changes = (await app_client.fake_crm.attendance_changes(None)).changes

    async def poll():
        async with dbmod.session_factory()() as s:
            await apply_changes(s, changes)
            await s.commit()

    await asyncio.gather(poll(), poll(), poll())
    assert await db.scalar(select(func.count()).select_from(CrmEvent)) == 1
    assert await db.scalar(select(func.count()).select_from(WorkSession)) == 1
