"""An admin locks and unlocks a laptop by hand (POST /api/crm/devices/{id}/lock and /unlock)."""

import pytest
from sqlalchemy import select

from app.core import db as dbmod
from app.models import Alert, AuditLog, Device, Employee, LockEvent, UnlockRequest
from app.services.attendance import refresh_device_states
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, seed_people

OWNER = {**CRM_HEADERS, "X-Actor": "HR-1"}  # linked to an owner account
MANAGER = {**CRM_HEADERS, "X-Actor": "MGR-1"}  # EMP-1's manager, without a monitoring account
USUAL = "An admin locked this laptop. Ask your admin to unlock it."


@pytest.fixture
def sent(monkeypatch):
    out = []

    async def send(device_id, message):
        out.append(message)

    monkeypatch.setattr("app.services.admin_lock.hub.send", send)
    return out


async def _setup(client, punched_in=True):
    await seed_people(client)
    owner = await make_admin(client, crm_employee_id="HR-1")
    dev, reg = await enroll(client, owner)
    if punched_in:
        await crm_event(client, "EMP-1", "punch_in", ago(120))
    return owner, dev, reg["device_id"]


async def _do(client, what, device_id, headers=OWNER, message=None):
    body = {"message": message} if what == "lock" else None
    return await client.post(f"/api/crm/devices/{device_id}/{what}", headers=headers, json=body)


async def _state(client, dev):
    return (await client.get("/api/agent/state", headers=dev)).json()


async def _ask(client, dev, lock_id):
    r = await client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": lock_id, "reason_code": "other", "reason_text": "x"}
    )
    assert r.status_code == 200, r.text
    return r.json()["unlock_request_id"]


async def _decide(client, request_id, headers, decision="approved"):
    path = f"/api/crm/unlock-requests/{request_id}/decision"
    return await client.post(path, headers=headers, json={"decision": decision})


async def test_lock_and_unlock(app_client, db, sent):
    _, dev, did = await _setup(app_client)
    sent.clear()
    r = await _do(app_client, "lock", did, message="  Please call IT.  ")
    assert r.status_code == 200, r.text
    lock_id = r.json()["lock_event_id"]
    s = await _state(app_client, dev)
    assert (s["state"], s["lock_event_id"], s["lock_message"]) == ("LOCKED", lock_id, "Please call IT.")
    assert (sent[-1]["type"], sent[-1]["state"], sent[-1]["lock_event_id"], sent[-1]["lock_message"]) == (
        "state.changed", "LOCKED", lock_id, "Please call IT.",
    )  # fmt: skip
    assert (await _do(app_client, "lock", did)).status_code == 409

    r = await _do(app_client, "unlock", did)
    assert r.json() == {"ok": True, "state": "WORKING"}
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert sent[-1]["state"] == "WORKING" and "lock_event_id" not in sent[-1]
    assert (await _do(app_client, "unlock", did)).status_code == 409
    rows = (await db.scalars(select(AuditLog).where(AuditLog.action.like("device_%locked")).order_by(AuditLog.id))).all()
    assert [r.action for r in rows] == ["device_locked", "device_unlocked"]
    assert all(r.actor.startswith("admin:") for r in rows) and rows[0].data["message"] == "Please call IT."


@pytest.mark.parametrize("message", [None, "", "   "])
async def test_without_a_message_the_usual_text_is_shown(app_client, message):
    _, dev, did = await _setup(app_client)
    assert (await _do(app_client, "lock", did, message=message)).status_code == 200
    assert (await _state(app_client, dev))["lock_message"] == USUAL


async def test_who_may(app_client):
    _, dev, did = await _setup(app_client)
    for what in ("lock", "unlock"):
        path = f"/api/crm/devices/{did}/{what}"
        assert (await app_client.post(path, json={})).status_code == 401
        for who in (CRM_HEADERS, MANAGER, {**CRM_HEADERS, "X-Actor": "EMP-1"}):
            assert (await _do(app_client, what, did, who)).status_code == 403
        assert (await _do(app_client, what, 9999)).status_code == 404
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert (await _do(app_client, "lock", did, message="x" * 301)).status_code == 422


async def test_never_your_own_laptop(app_client):
    owner, _, _ = await _setup(app_client)
    dev, reg = await enroll(app_client, owner, "HR-1", "OWN")
    r = await _do(app_client, "lock", reg["device_id"])
    assert r.status_code == 409 and "your own" in r.json()["detail"]
    await make_admin(app_client, role="it", email="it@test.local", crm_employee_id="EMP-3")
    assert (await _do(app_client, "lock", reg["device_id"], {**CRM_HEADERS, "X-Actor": "EMP-3"})).status_code == 200
    r = await _do(app_client, "unlock", reg["device_id"])
    assert r.status_code == 409 and "your own" in r.json()["detail"]
    assert (await _state(app_client, dev))["state"] == "LOCKED"


async def test_off_duty_and_check_out_never_opens_it(app_client, check_out_unlocks, db):
    _, dev, did = await _setup(app_client, punched_in=False)
    assert (await _state(app_client, dev))["state"] == "OFF_DUTY"
    assert (await _do(app_client, "lock", did)).status_code == 200
    await crm_event(app_client, "EMP-1", "punch_in", ago(5))
    await crm_event(app_client, "EMP-1", "punch_out", ago(1))
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    await refresh_device_states(db, [emp.id])
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    assert (await _do(app_client, "unlock", did)).json()["state"] == "OFF_DUTY"


async def test_a_meeting_does_not_stop_it(app_client):
    _, dev, did = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", ago(5), break_type="meeting_online")
    assert (await _do(app_client, "lock", did)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "LOCKED"


async def test_the_managers_approval_does_not_open_an_admins_lock(app_client):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did, message="Stop")).json()["lock_event_id"]
    req = await _ask(app_client, dev, lock_id)
    for decision in ("approved", "rejected"):
        assert (await _decide(app_client, req, MANAGER, decision)).status_code == 403
    [row] = (await app_client.get("/api/crm/unlock-requests", headers=CRM_HEADERS)).json()["requests"]
    assert (row["kind"], row["message"]) == ("admin", "Stop")
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    assert (await _decide(app_client, req, OWNER)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"


async def test_the_manager_still_approves_an_automatic_lock(app_client):
    _, dev, _ = await _setup(app_client)
    gap = {"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()}
    d = (await app_client.post("/api/agent/lock-events", headers=dev, json=gap)).json()
    req = await _ask(app_client, dev, d["lock_event_id"])
    assert (await _decide(app_client, req, MANAGER)).status_code == 200


async def test_unlock_opens_an_automatic_lock_and_settles_its_request(app_client, db):
    _, dev, did = await _setup(app_client)
    gap = {"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()}
    d = (await app_client.post("/api/agent/lock-events", headers=dev, json=gap)).json()
    assert (await _do(app_client, "lock", did)).status_code == 409  # locked already
    req = await _ask(app_client, dev, d["lock_event_id"])
    assert (await _do(app_client, "unlock", did)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"
    r = await db.get(UnlockRequest, req)
    assert r.decision == "approved" and r.decided_by_admin_id is not None
    assert (await db.scalar(select(Alert).where(Alert.type == "lock.requested"))).resolved_at is not None
    assert (await _decide(app_client, req, OWNER, "rejected")).status_code == 409  # a late "no" never locks it again


async def test_a_gap_reported_while_locked_keeps_the_admins_lock_and_text(app_client, db):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did, message="Stop")).json()["lock_event_id"]
    le = await db.get(LockEvent, lock_id)
    le.closed_at = le.reopened_at = ago(60)  # locked an hour ago, then shut for half an hour
    await db.commit()
    gap = {"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()}
    d = (await app_client.post("/api/agent/lock-events", headers=dev, json=gap)).json()
    assert (d["action"], d["lock_event_id"], d["message"]) == ("lock", lock_id, "Stop")
    assert (await _do(app_client, "unlock", did)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"


async def test_a_lost_push_still_locks(app_client, monkeypatch):
    _, dev, did = await _setup(app_client)

    async def down(*a):
        raise ConnectionError("redis is down")

    monkeypatch.setattr("app.services.admin_lock.hub.send", down)
    assert (await _do(app_client, "lock", did)).status_code == 200
    assert (await app_client.post("/api/agent/heartbeat", headers=dev, json={})).json()["state"] == "LOCKED"


async def test_a_removed_laptop(app_client):
    _, _, did = await _setup(app_client)
    await _do(app_client, "lock", did)
    assert (await app_client.post(f"/api/crm/devices/{did}/revoke", headers=OWNER)).status_code == 200
    async with dbmod.session_factory()() as s:
        assert (await s.get(Device, did)).state == "OFF_DUTY"
        assert (await s.scalar(select(LockEvent))).status == "released"
    for what in ("lock", "unlock"):
        assert (await _do(app_client, what, did)).status_code == 409
