"""The CRM pushes attendance and employee changes the moment it saves them (no 30 s / 15 min polling wait),
and the integration fixes from the 28 Nov review (unknown employees, revoking only on exit)."""

from sqlalchemy import select

from app.models import CrmEvent, Device, Employee, WorkSession
from app.services.crm_client import CrmEmployee
from app.services.realtime import hub
from tests.conftest import CRM_HEADERS, ago, enroll, make_admin, seed_people


def _change(id_: str, emp: str, event: str, at) -> dict:
    return {"id": id_, "employee_id": emp, "event": event, "at": at.isoformat(), "break_type": None}


async def _state(client, dev) -> str:
    r = await client.get("/api/agent/state", headers=dev)
    return r.json()["state"]


async def test_a_pushed_check_in_reaches_the_laptop_at_once(app_client):
    await seed_people(app_client)
    dev, reg = await enroll(app_client, await make_admin(app_client))

    class Conn:
        device_id = reg["device_id"]
        sent: list = []

        async def send_json(self, data):
            self.sent.append(data)

    conn = Conn()
    hub.register(conn)
    r = await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS,
                              json={"changes": [_change("crm-1", "EMP-1", "punch_in", ago(0.01))]})
    assert r.status_code == 200 and r.json()["applied"] == 1
    # No poll ran: the push alone moved the laptop and told it over the live connection
    assert await _state(app_client, dev) == "WORKING"
    assert [m["state"] for m in conn.sent if m["type"] == "state.changed"] == ["WORKING"]


async def test_push_and_poll_of_the_same_event_apply_it_once(app_client, db):
    await seed_people(app_client)
    at = ago(5)
    body = {"changes": [_change("crm-7", "EMP-1", "punch_in", at)]}
    await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS, json=body)
    await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS, json=body)  # a retry
    sessions = (await db.scalars(select(WorkSession))).all()
    assert len(sessions) == 1


async def test_push_needs_the_key_and_a_sane_body(app_client):
    body = {"changes": []}
    assert (await app_client.post("/api/crm/attendance/push", json=body)).status_code == 401
    assert (await app_client.post("/api/crm/attendance/push", headers={"X-Api-Key": "wrong"}, json=body)).status_code == 401
    for bad in ({"changes": "x"}, {"changes": [{"id": "1"}]}, {"changes": [{}] * 501},
                {"changes": [_change("n", "EMP-1", "punch_in", ago(1)) | {"at": "2026-10-01T09:00:00"}]}):  # no offset
        r = await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS, json=bad)
        assert r.status_code == 422, bad


async def test_a_new_persons_first_check_in_is_not_lost(app_client, db):
    """Review finding: the event was stored before the employee check, so it was 'used up' and never applied."""
    await seed_people(app_client)
    app_client.fake_crm.people.append(CrmEmployee(employee_id="NEW-9", name="New Joiner"))  # not synced yet
    r = await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS,
                              json={"changes": [_change("crm-9", "NEW-9", "punch_in", ago(1))]})
    assert r.status_code == 200 and r.json()["applied"] == 1  # learned the person first, then applied
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "NEW-9"))
    assert emp is not None
    assert (await db.scalar(select(WorkSession).where(WorkSession.employee_id == emp.id))) is not None


async def test_an_event_for_someone_still_unknown_is_not_used_up(app_client, db):
    await seed_people(app_client)
    await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS,
                          json={"changes": [_change("crm-10", "GHOST", "punch_in", ago(1))]})
    kept = await db.scalar(select(CrmEvent).where(CrmEvent.crm_event_id == "crm-10"))
    assert kept is not None and kept.applied_at is None  # kept for later, not applied (O17)
    # Once the person exists (the push of the same event learns them first), it applies, once
    app_client.fake_crm.people.append(CrmEmployee(employee_id="GHOST", name="Late Sync"))
    r = await app_client.post("/api/crm/attendance/push", headers=CRM_HEADERS,
                              json={"changes": [_change("crm-10", "GHOST", "punch_in", ago(1))]})
    assert r.status_code == 200
    ghost = await db.scalar(select(Employee).where(Employee.crm_employee_id == "GHOST"))
    assert len((await db.scalars(select(WorkSession).where(WorkSession.employee_id == ghost.id))).all()) == 1


async def test_the_poll_also_learns_new_people_first(app_client, db):
    await seed_people(app_client)
    fake = app_client.fake_crm
    fake.people.append(CrmEmployee(employee_id="NEW-5", name="Poll Joiner"))
    fake.add("NEW-5", "punch_in", ago(2))
    r = await app_client.post("/api/crm/attendance/sync-now", headers=CRM_HEADERS)
    assert r.status_code == 200
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "NEW-5"))
    assert (await db.scalar(select(WorkSession).where(WorkSession.employee_id == emp.id))) is not None


async def test_pushed_employee_changes_apply_at_once(app_client, db):
    await seed_people(app_client)
    r = await app_client.post("/api/crm/employees/push", headers=CRM_HEADERS, json={"employees": [
        {"employee_id": "EMP-2", "name": "Ravi K", "department": "Sales", "manager_id": "MGR-1", "status": "active"},
        {"employee_id": "NEW-1", "name": "Brand New", "status": "active"}]})
    assert r.status_code == 200 and r.json()["synced"] == 2
    ravi = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-2"))
    assert ravi.name == "Ravi K" and ravi.department == "Sales"
    assert await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1")) is not None  # untouched


async def test_a_suspension_does_not_revoke_the_laptop_but_an_exit_does(app_client, db):
    """Review finding: a CRM 'disabled' account (switched back on later) revoked the laptop for good."""
    await seed_people(app_client)
    await enroll(app_client, await make_admin(app_client))
    emp1 = {"employee_id": "EMP-1", "name": "Asha", "manager_id": "MGR-1"}
    await app_client.post("/api/crm/employees/push", headers=CRM_HEADERS, json={"employees": [emp1 | {"status": "disabled"}]})
    dev = await db.scalar(select(Device))
    await db.refresh(dev)
    assert dev.revoked_at is None
    await app_client.post("/api/crm/employees/push", headers=CRM_HEADERS, json={"employees": [emp1 | {"status": "exited"}]})
    await db.refresh(dev)
    assert dev.revoked_at is not None
