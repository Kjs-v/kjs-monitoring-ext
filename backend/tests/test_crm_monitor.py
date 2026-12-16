"""One person's day, screenshots, team reports and laptops, for the CRM's Employee Monitoring pages."""

import io
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from app.core import db as dbmod
from app.core.runtime_config import get_runtime_config
from app.models import Alert, AuditLog, DailySummary, Device, Employee, LockEvent, UnlockRequest
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people

OWNER = {**CRM_HEADERS, "X-Actor": "HR-1"}  # linked to an owner account below
NOBODY = {**CRM_HEADERS, "X-Actor": "EMP-3"}


def _today():
    return now().astimezone(get_runtime_config().config.tz).date()


async def _setup(client):
    await seed_people(client)
    owner = await make_admin(client, crm_employee_id="HR-1")
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(120))
    return dev, reg


async def _span(client, dev, a, b, app="excel.exe", idle=False, source="app", domain=None):
    r = await client.post("/api/agent/events", headers=dev, json={"events": [
        {"source": source, "started_at": ago(a).isoformat(), "ended_at": ago(b).isoformat(), "app_name": app,
         "domain": domain, "is_idle": idle}]})
    assert r.status_code == 200, r.text


async def _shot(client, dev):
    buf = io.BytesIO()
    Image.new("RGB", (64, 64), (1, 2, 3)).save(buf, "WEBP")
    r = await client.post("/api/agent/screenshots", headers=dev, data={"taken_at": now().isoformat()},
                          files={"file": ("s.webp", buf.getvalue(), "image/webp")})
    assert r.json()["stored"] is True


async def _get(client, path, headers=CRM_HEADERS, **params):
    return await client.get(f"/api/crm/{path}", headers=headers, params=params)


async def _count(model):
    async with dbmod.session_factory()() as db:
        return len((await db.scalars(select(model))).all())


@pytest.mark.parametrize("path", ["person-day", "screenshots", "reports/team", "devices"])
async def test_every_call_needs_the_key(app_client, path):
    assert (await app_client.get(f"/api/crm/{path}")).status_code == 401


async def test_a_persons_day(app_client):
    dev, _ = await _setup(app_client)
    await _span(app_client, dev, 60, 40)
    await _span(app_client, dev, 40, 30, idle=True)
    r = await _get(app_client, "person-day", employee_id="EMP-1", date=_today().isoformat())
    assert r.status_code == 200, r.text
    b = r.json()
    assert b["day"]["active_min"] == 20 and b["live"]["status"] == "WORKING" and not b["cut"]
    assert [s["is_idle"] for s in b["spans"]] == [False, True] and b["kept"]["activity_days"] >= 1
    assert "window_title" not in str(b["spans"])  # titles can hold private text: not sent


async def test_a_persons_locks_and_alerts(app_client):
    dev, _ = await _setup(app_client)
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    await app_client.post("/api/agent/unlock-requests", headers=dev,
                          json={"lock_event_id": r.json()["lock_event_id"], "reason_code": "meeting"})
    b = (await _get(app_client, "person-day", employee_id="EMP-1", date=_today().isoformat())).json()
    assert b["locks"][0]["reason"] == "meeting" and b["locks"][0]["decision"] is None
    assert [a["type"] for a in b["alerts"]] == ["lock.requested"]


async def test_someone_without_a_laptop_has_an_empty_day_and_no_row_is_made(app_client):
    await _setup(app_client)
    b = (await _get(app_client, "person-day", employee_id="EMP-2", date=_today().isoformat())).json()
    assert b["day"] is None and b["spans"] == [] and await _count(DailySummary) == 0


async def test_a_future_day_makes_no_row(app_client):
    await _setup(app_client)
    r = await _get(app_client, "person-day", employee_id="EMP-1", date=(_today() + timedelta(days=30)).isoformat())
    assert r.json()["day"] is None and await _count(DailySummary) == 0


async def test_numbers_are_not_built_again_on_every_read(app_client):
    await _setup(app_client)
    q = {"employee_id": "EMP-1", "date": _today().isoformat()}
    await _get(app_client, "person-day", **q)
    async with dbmod.session_factory()() as db:
        before = (await db.scalar(select(DailySummary))).updated_at
    await _get(app_client, "person-day", **q)
    async with dbmod.session_factory()() as db:
        assert (await db.scalar(select(DailySummary))).updated_at == before


async def test_a_lock_asked_twice_is_one_lock_with_the_last_request(app_client):
    dev, _ = await _setup(app_client)
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    lock = r.json()["lock_event_id"]
    async with dbmod.session_factory()() as db:
        db.add(UnlockRequest(lock_event_id=lock, reason_code="meeting", decision="rejected", decided_at=ago(1)))
        await db.commit()
        db.add(UnlockRequest(lock_event_id=lock, reason_code="power_issue"))
        await db.commit()
    b = (await _get(app_client, "person-day", employee_id="EMP-1", date=_today().isoformat())).json()
    assert [(x["id"], x["reason"], x["decision"]) for x in b["locks"]] == [(lock, "power_issue", None)]


async def test_the_first_day_of_deleted_activity_is_not_rebuilt(app_client):
    await _setup(app_client)
    day = _today() - timedelta(days=get_runtime_config().config.retention.activity_days)
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        db.add(DailySummary(employee_id=emp.id, date=day.isoformat(), worked_min=480, updated_at=ago(1)))
        await db.commit()
    r = await _get(app_client, "reports/daily", employee_id="EMP-1", date=day.isoformat())
    assert r.json()["worked_min"] == 480


async def test_an_old_day_is_never_rebuilt(app_client):
    await _setup(app_client)
    day = _today() - timedelta(days=400)
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        db.add(DailySummary(employee_id=emp.id, date=day.isoformat(), worked_min=480, updated_at=ago(1)))
        await db.commit()
    b = (await _get(app_client, "person-day", employee_id="EMP-1", date=day.isoformat())).json()
    assert b["day"]["worked_min"] == 480
    r = await _get(app_client, "reports/daily", employee_id="EMP-1", date=day.isoformat())  # the older call too
    assert r.json()["worked_min"] == 480


async def test_unknown_person_is_404(app_client):
    await _setup(app_client)
    assert (await _get(app_client, "person-day", employee_id="X", date=_today().isoformat())).status_code == 404


# ---------- Screenshots ----------
async def test_screenshots_need_a_linked_account_and_are_audited(app_client):
    dev, _ = await _setup(app_client)
    await _shot(app_client, dev)
    q = {"employee_id": "EMP-1", "date": _today().isoformat()}
    for headers in (CRM_HEADERS, NOBODY, {**CRM_HEADERS, "X-Actor": "no-such"}):
        assert (await _get(app_client, "screenshots", headers, **q)).status_code == 403
    shots = (await _get(app_client, "screenshots", OWNER, **q)).json()["screenshots"]
    assert len(shots) == 1
    async with dbmod.session_factory()() as db:
        row = await db.scalar(select(AuditLog).where(AuditLog.action == "view_screenshots"))
        assert row.target == "employee:EMP-1" and row.data["via"] == "crm"
    sid = shots[0]["id"]
    for kind in ("thumb", "full"):
        r = await _get(app_client, f"screenshots/{sid}/{kind}", OWNER, employee_id="EMP-1")
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and "no-store" in r.headers["cache-control"]
    assert (await _get(app_client, f"screenshots/{sid}/full", NOBODY, employee_id="EMP-1")).status_code == 403
    assert (await _get(app_client, f"screenshots/{sid}/full", OWNER, employee_id="EMP-2")).status_code == 404  # not theirs
    assert (await _get(app_client, f"screenshots/{sid}/raw", OWNER, employee_id="EMP-1")).status_code == 404


async def test_a_managers_account_is_not_enough_for_screenshots(app_client):
    await _setup(app_client)
    await make_admin(app_client, role="manager", email="m@test.local", crm_employee_id="MGR-1")
    r = await _get(app_client, "screenshots", {**CRM_HEADERS, "X-Actor": "MGR-1"}, employee_id="EMP-1", date=_today().isoformat())
    assert r.status_code == 403


# ---------- Reports ----------
async def test_team_report_adds_up_saved_days(app_client):
    await _setup(app_client)
    d = _today()
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        for back, worked, good, bad in ((1, 400, 300, 100), (2, 500, 300, 0), (3, 0, 0, 0), (40, 999, 1, 1)):
            db.add(DailySummary(employee_id=emp.id, date=(d - timedelta(days=back)).isoformat(), worked_min=worked,
                                productive_min=good, unproductive_min=bad, updated_at=ago(1)))
        await db.commit()
    r = await _get(app_client, "reports/team", **{"from": (d - timedelta(days=6)).isoformat(), "to": d.isoformat()})
    assert r.status_code == 200
    (p,) = r.json()["people"]
    assert (p["employee_id"], p["days"], p["worked_min"], p["productive_pct"]) == ("EMP-1", 2, 900, 85.71)


@pytest.mark.parametrize("back", [(0, 1), (200, 0)])
async def test_team_report_range_is_checked(app_client, back):
    await _setup(app_client)
    f, t = (_today() - timedelta(days=b) for b in back)
    if back == (0, 1):  # backwards
        assert f > t
    r = await _get(app_client, "reports/team", **{"from": f.isoformat(), "to": t.isoformat()})
    assert r.status_code == 422


# ---------- Laptops ----------
async def test_laptops_are_listed_with_their_person(app_client):
    await _setup(app_client)
    b = (await _get(app_client, "devices")).json()
    assert b["devices"][0]["employee_id"] == "EMP-1" and b["devices"][0]["revoked_at"] is None and b["screenshot_interval_min"]


async def test_removing_a_laptop_closes_its_lock_and_alerts(app_client):
    dev, reg = await _setup(app_client)
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    await app_client.post("/api/agent/unlock-requests", headers=dev,
                          json={"lock_event_id": r.json()["lock_event_id"], "reason_code": "meeting"})
    path = f"/api/crm/devices/{reg['device_id']}/revoke"
    assert (await app_client.post(path, headers=NOBODY)).status_code == 403
    for _ in range(2):  # twice is fine
        assert (await app_client.post(path, headers=OWNER)).status_code == 200
    assert (await app_client.get("/api/agent/state", headers=dev)).status_code == 401
    async with dbmod.session_factory()() as db:
        assert (await db.scalar(select(LockEvent))).status == "released"
        assert (await db.scalar(select(UnlockRequest))).decision == "released"
        assert (await db.scalar(select(Alert))).resolved_at is not None
        d = await db.get(Device, reg["device_id"])
        assert d.revoked_at is not None and d.state == "OFF_DUTY"  # not left on the lock screen
        n = len((await db.scalars(select(AuditLog).where(AuditLog.action == "revoke_device"))).all())
    assert n == 1
    b = (await _get(app_client, "devices")).json()["devices"][0]
    assert not b["online"] and b["state"] == "OFF_DUTY"


async def test_a_lost_unlock_message_is_sent_again(app_client, monkeypatch):
    _, reg = await _setup(app_client)
    path, sent = f"/api/crm/devices/{reg['device_id']}/revoke", []

    async def down(*a):
        raise ConnectionError("redis is down")

    async def ok(device_id, message):
        sent.append((device_id, message["state"]))

    monkeypatch.setattr("app.services.devices.hub.send", down)
    assert (await app_client.post(path, headers=OWNER)).status_code == 200  # removed all the same
    monkeypatch.setattr("app.services.devices.hub.send", ok)
    assert (await app_client.post(path, headers=OWNER)).status_code == 200
    assert sent == [(reg["device_id"], "OFF_DUTY")]


async def test_removing_again_frees_a_laptop_removed_elsewhere(app_client, monkeypatch):
    dev, reg = await _setup(app_client)
    await app_client.post("/api/agent/lock-events", headers=dev,
                          json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    async with dbmod.session_factory()() as db:  # as the dashboard does: removed, still LOCKED
        (await db.get(Device, reg["device_id"])).revoked_at = now()
        await db.commit()
    sent = []

    async def ok(device_id, message):
        sent.append(message["state"])

    monkeypatch.setattr("app.services.devices.hub.send", ok)
    assert (await app_client.post(f"/api/crm/devices/{reg['device_id']}/revoke", headers=OWNER)).status_code == 200
    assert sent == ["OFF_DUTY"]
    async with dbmod.session_factory()() as db:
        assert (await db.scalar(select(LockEvent))).status == "released"


async def test_the_day_is_built_also_after_the_laptop_was_removed(app_client):
    dev, reg = await _setup(app_client)
    await _span(app_client, dev, 60, 40)
    assert (await app_client.post(f"/api/crm/devices/{reg['device_id']}/revoke", headers=OWNER)).status_code == 200
    b = (await _get(app_client, "person-day", employee_id="EMP-1", date=_today().isoformat())).json()
    assert b["day"]["active_min"] == 20


async def test_a_laptop_removed_meanwhile_is_not_locked(app_client, monkeypatch):
    dev, reg = await _setup(app_client)
    from app.services import lock_engine
    real = lock_engine.refresh_employee

    async def slow(*a, **k):  # the laptop is removed while the lock waits for the CRM
        out = await real(*a, **k)
        async with dbmod.session_factory()() as db:
            d = await db.get(Device, reg["device_id"])
            d.revoked_at, d.state = now(), "OFF_DUTY"
            await db.commit()
        return out

    monkeypatch.setattr(lock_engine, "refresh_employee", slow)
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    assert r.json()["action"] == "none"
    async with dbmod.session_factory()() as db:
        assert (await db.get(Device, reg["device_id"])).state == "OFF_DUTY"


async def test_a_new_laptop_token(app_client):
    await _setup(app_client)
    body = {"crm_employee_id": "EMP-2"}
    assert (await app_client.post("/api/crm/enroll-tokens", headers=NOBODY, json=body)).status_code == 403
    r = await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json=body)
    assert r.status_code == 200 and r.json()["enroll_token"] in r.json()["install_command"]
    r = await app_client.post("/api/agent/register", json={"enroll_token": r.json()["enroll_token"], "hostname": "NEW"})
    assert r.status_code == 200
    async with dbmod.session_factory()() as db:
        (await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-3"))).status = "disabled"
        await db.commit()
    r = await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json={"crm_employee_id": "EMP-3"})
    assert r.status_code == 409


async def test_closing_an_alert(app_client):
    await _setup(app_client)
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        a, waiting = Alert(type="agent.offline", employee_id=emp.id), Alert(type="lock.requested", employee_id=emp.id)
        passed_on = Alert(type="lock.escalated", employee_id=emp.id)
        db.add_all([a, waiting, passed_on])
        await db.commit()
        ids = a.id, waiting.id, passed_on.id
    assert (await app_client.post(f"/api/crm/alerts/{ids[0]}/resolve", headers=NOBODY, json={})).status_code == 403
    assert (await app_client.post(f"/api/crm/alerts/{ids[0]}/resolve", headers=OWNER, json={"note": "seen"})).status_code == 200
    for i in ids[1:]:
        assert (await app_client.post(f"/api/crm/alerts/{i}/resolve", headers=OWNER, json={})).status_code == 409
    assert (await app_client.post("/api/crm/alerts/999/resolve", headers=OWNER, json={})).status_code == 404
    async with dbmod.session_factory()() as db:
        assert (await db.get(Alert, ids[0])).resolved_at and (await db.get(Alert, ids[1])).resolved_at is None


async def test_a_removed_laptops_connection_unlocks_it_before_closing(app_client):
    from app.api.ws import agent_ws
    dev, reg = await _setup(app_client)

    class Ws:
        headers, query_params, sent, closed, pings = dev, {}, [], None, 0

        async def accept(self): ...

        async def send_json(self, data):
            self.sent.append(data)

        async def receive_json(self):
            self.pings += 1
            if self.pings == 1:
                async with dbmod.session_factory()() as db:
                    d = await db.get(Device, reg["device_id"])
                    d.revoked_at, d.state = now(), "LOCKED"  # removed in the dashboard while locked
                    await db.commit()
            return {"type": "ping"}

        async def close(self, code):
            self.closed = code

    ws = Ws()
    ws.headers = {k.lower(): v for k, v in dev.items()}
    await agent_ws(ws)
    assert ws.closed == 4401 and ws.sent[-1]["type"] == "state.changed" and ws.sent[-1]["state"] == "OFF_DUTY"


async def test_a_laptop_link_that_never_expires(app_client):
    await _setup(app_client)
    r = await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json={"crm_employee_id": "EMP-2", "valid_hours": None})
    assert r.status_code == 200 and r.json()["expires_at"] is None
    token = r.json()["enroll_token"]
    async with dbmod.session_factory()() as db:  # years later, still good
        from app.models import EnrollToken
        t = await db.scalar(select(EnrollToken).order_by(EnrollToken.id.desc()).limit(1))
        t.created_at = now() - timedelta(days=3000)
        await db.commit()
    r = await app_client.post("/api/agent/register", json={"enroll_token": token, "hostname": "OLD-LINK"})
    assert r.status_code == 200, r.text
    r = await app_client.post("/api/agent/register", json={"enroll_token": token, "hostname": "AGAIN"})
    assert r.status_code == 401  # still only once


async def test_a_laptop_link_with_custom_hours(app_client):
    await _setup(app_client)
    r = await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json={"crm_employee_id": "EMP-2", "valid_hours": 24 * 90})
    assert r.status_code == 200
    from datetime import datetime
    left = datetime.fromisoformat(r.json()["expires_at"]) - now()
    assert timedelta(days=89) < left <= timedelta(days=90)
    for bad in (0, -5, 24 * 365 * 10 + 1):
        r = await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json={"crm_employee_id": "EMP-2", "valid_hours": bad})
        assert r.status_code == 422


async def test_open_laptop_links_can_be_listed_and_cancelled(app_client):
    await _setup(app_client)
    body = {"crm_employee_id": "EMP-2", "valid_hours": None}
    a = (await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json=body)).json()
    await app_client.post("/api/crm/enroll-tokens", headers=OWNER, json={"crm_employee_id": "EMP-3", "valid_hours": 1})
    assert (await app_client.get("/api/crm/enroll-tokens", headers=NOBODY)).status_code == 403
    r = await app_client.get("/api/crm/enroll-tokens", headers=OWNER)
    assert r.status_code == 200
    links = r.json()
    assert [x["crm_employee_id"] for x in links] == ["EMP-3", "EMP-2"]  # the one used by _setup is not listed
    never = next(x for x in links if x["crm_employee_id"] == "EMP-2")
    assert never["expires_at"] is None and "enroll_token" not in never

    assert (await app_client.post(f"/api/crm/enroll-tokens/{never['id']}/cancel", headers=NOBODY)).status_code == 403
    r = await app_client.post(f"/api/crm/enroll-tokens/{never['id']}/cancel", headers=OWNER)
    assert r.status_code == 200
    assert (await app_client.post(f"/api/crm/enroll-tokens/{never['id']}/cancel", headers=OWNER)).status_code == 404
    r = await app_client.post("/api/agent/register", json={"enroll_token": a["enroll_token"], "hostname": "X"})
    assert r.status_code == 401  # a cancelled link no longer works
    assert [x["crm_employee_id"] for x in (await app_client.get("/api/crm/enroll-tokens", headers=OWNER)).json()] == ["EMP-3"]
    async with dbmod.session_factory()() as db:
        assert await db.scalar(select(AuditLog).where(AuditLog.action == "cancel_enroll_token"))
