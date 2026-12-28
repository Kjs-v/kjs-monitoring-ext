"""An admin locks and unlocks a laptop by hand (POST /api/crm/devices/{id}/lock and /unlock)."""

import pytest
from sqlalchemy import select, update

from app.core import db as dbmod
from app.models import Alert, AuditLog, Device, Employee, LockEvent, UnlockRequest
from app.services import admin_lock, attendance, lock_engine
from app.services.attendance import refresh_device_states
from app.services.lock_engine import escalate_pending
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
    assert r.json() == {"ok": True, "state": "WORKING", "approved_requests": 0}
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
    [row] = (await app_client.get("/api/crm/devices", headers=CRM_HEADERS)).json()["devices"]
    assert row["unlock_request"] == {"reason_code": "other", "reason_text": "x"}  # the admin sees it before Unlock
    assert (await _do(app_client, "unlock", did)).json()["approved_requests"] == 1
    [row] = (await app_client.get("/api/crm/devices", headers=CRM_HEADERS)).json()["devices"]
    assert row["unlock_request"] is None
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


async def _gap(client, dev, closed, reopened=0.0):
    body = {"closed_at": ago(closed).isoformat(), "reopened_at": ago(reopened).isoformat()}
    r = await client.post("/api/agent/lock-events", headers=dev, json=body)
    assert r.status_code == 200, r.text
    return r.json(), body


async def _locked_between(db, lock_id, start, end=None):
    """As if the admin had locked it `start` minutes ago (and unlocked it `end` minutes ago)."""
    le = await db.get(LockEvent, lock_id, populate_existing=True)
    le.closed_at = le.reopened_at = ago(start)
    if end is not None:
        le.unlocked_at = ago(end)
    await db.commit()


async def test_time_shut_before_the_admins_lock_still_reaches_the_reports(app_client, db):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did, message="Stop")).json()["lock_event_id"]
    await _locked_between(db, lock_id, 5)  # shut for an hour, locked by an admin 5 minutes before it was opened
    d, body = await _gap(app_client, dev, 60)
    assert (d["action"], d["lock_event_id"], d["message"]) == ("lock", lock_id, "Stop")
    again = (await app_client.post("/api/agent/lock-events", headers=dev, json=body)).json()
    assert (again["action"], again["lock_event_id"]) == ("lock", lock_id)  # sent twice: stored once
    [gap] = (await db.scalars(select(LockEvent).where(LockEvent.kind == "closed"))).all()
    assert gap.status == "recorded" and 54.8 <= float(gap.working_gap_min) <= 55.2  # not the 5 locked minutes
    assert (await _do(app_client, "unlock", did)).json()["state"] == "WORKING"


@pytest.mark.parametrize("kind", ["closed", "idle"])
async def test_time_locked_by_an_admin_never_locks_it_again(app_client, db, kind):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did)).json()["lock_event_id"]
    assert (await _do(app_client, "unlock", did)).status_code == 200
    await _locked_between(db, lock_id, 60, 2)
    body = {"closed_at": ago(65).isoformat(), "reopened_at": ago(0).isoformat(), "kind": kind}  # 5 before + 2 after
    d = (await app_client.post("/api/agent/lock-events", headers=dev, json=body)).json()
    assert (d["action"], d["reason"]) == ("none", "below_threshold")
    assert (await _state(app_client, dev))["state"] == "WORKING"


async def test_shut_long_after_the_unlock_still_locks(app_client, db):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did)).json()["lock_event_id"]
    await _do(app_client, "unlock", did)
    await _locked_between(db, lock_id, 60, 30)
    d, _ = await _gap(app_client, dev, 50)
    assert d["action"] == "lock" and 29.8 <= d["working_gap_min"] <= 30.2  # only since the unlock


async def test_its_request_waits_for_the_admins_not_the_manager(app_client, db):
    _, dev, did = await _setup(app_client)
    lock_id = (await _do(app_client, "lock", did)).json()["lock_event_id"]
    rid = await _ask(app_client, dev, lock_id)
    req = await db.get(UnlockRequest, rid)
    req.requested_at = ago(60)
    await db.commit()
    assert await escalate_pending(db) == 1
    await db.refresh(req)
    assert req.approver_id is None and req.escalated_at is not None
    for who in ("MGR-1", "HR-1"):  # the manager and the backup approver
        r = await app_client.get("/api/crm/unlock-requests", headers=CRM_HEADERS, params={"manager_id": who})
        assert r.json()["requests"] == []
    alerts = (await db.scalars(select(Alert).where(Alert.type.in_(["lock.requested", "lock.escalated"])))).all()
    assert [a.data["kind"] for a in alerts] == ["admin", "admin"]


async def test_locked_by_an_admin_while_the_crm_answers(app_client, db, monkeypatch):
    _, dev, did = await _setup(app_client)
    real, locks = lock_engine.refresh_employee, []

    async def slow(*a, **k):
        out = await real(*a, **k)
        locks.append((await _do(app_client, "lock", did, message="Stop")).json()["lock_event_id"])
        return out

    monkeypatch.setattr(lock_engine, "refresh_employee", slow)
    d, _ = await _gap(app_client, dev, 30)
    assert (d["action"], d["lock_event_id"], d["message"]) == ("lock", locks[0], "Stop")
    assert len((await db.scalars(select(LockEvent).where(LockEvent.status == "locked"))).all()) == 1
    rid = await _ask(app_client, dev, locks[0])
    assert (await _decide(app_client, rid, OWNER)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"  # nothing else keeps it locked


@pytest.mark.parametrize("event, state", [("punch_out", "OFF_DUTY"), ("break_start", "BREAK")])
async def test_an_attendance_change_at_the_same_moment_never_undoes_the_lock(app_client, db, monkeypatch, event, state):
    _, dev, did = await _setup(app_client)
    real, locked = attendance.attendance_state, []

    async def slow(*a, **k):  # the laptop was read as WORKING; an admin locks it before the new state is saved
        out = await real(*a, **k)
        if out == state and not locked:
            locked.append(await _do(app_client, "lock", did, message="Stop"))
        return out

    monkeypatch.setattr(attendance, "attendance_state", slow)
    await crm_event(app_client, "EMP-1", event, ago(0), break_type="lunch" if event == "break_start" else None)
    assert locked and locked[0].status_code == 200
    s = await _state(app_client, dev)
    assert (s["state"], s["lock_message"]) == ("LOCKED", "Stop")


async def test_removed_while_it_is_being_unlocked_stays_removed(app_client, db, monkeypatch):
    _, _, did = await _setup(app_client)
    await _do(app_client, "lock", did)
    real = admin_lock.resolve_lock_alerts

    async def slow(session, le):
        await real(session, le)
        await session.execute(update(Device).where(Device.id == did).values(revoked_at=ago(0), state="OFF_DUTY"))

    monkeypatch.setattr(admin_lock, "resolve_lock_alerts", slow)
    r = await _do(app_client, "unlock", did)
    assert r.status_code == 409 and "removed" in r.json()["detail"]
    assert await db.scalar(select(AuditLog.id).where(AuditLog.action == "device_unlocked")) is None
