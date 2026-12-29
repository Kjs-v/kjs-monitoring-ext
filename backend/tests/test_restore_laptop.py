"""Taking back the removal of a laptop (POST /api/crm/devices/{id}/restore)."""

import pytest
from sqlalchemy import select, update

from app.models import AuditLog, Device, Employee, LockEvent
from tests.conftest import enroll
from tests.test_admin_lock import MANAGER, _do, _setup, _state


async def _status(client, dev):
    return (await client.get("/api/agent/state", headers=dev)).status_code


async def test_a_locked_then_removed_laptop_comes_back_unlocked(app_client, db):
    _, dev, did = await _setup(app_client)
    assert (await _do(app_client, "lock", did)).status_code == 200
    assert (await _do(app_client, "revoke", did)).status_code == 200
    assert await _status(app_client, dev) == 401
    r = await _do(app_client, "restore", did)
    assert (r.status_code, r.json()) == (200, {"ok": True, "state": "WORKING"})
    s = await _state(app_client, dev)  # with the token it already has
    assert (s["state"], s["lock_event_id"]) == ("WORKING", None)
    assert await db.scalar(select(AuditLog.id).where(AuditLog.action == "restore_device")) is not None
    assert (await _do(app_client, "lock", did)).status_code == 200  # and it is a normal laptop again


async def test_a_lock_left_open_by_an_old_removal_is_closed(app_client, db):
    _, dev, did = await _setup(app_client)
    await _do(app_client, "lock", did)
    await db.execute(update(Device).where(Device.id == did).values(revoked_at=(await db.get(Device, did)).enrolled_at))
    await db.commit()
    assert (await _do(app_client, "restore", did)).status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert (await db.scalar(select(LockEvent))).status == "released"


async def test_only_admins_restore(app_client):
    _, dev, did = await _setup(app_client)
    await _do(app_client, "revoke", did)
    assert (await _do(app_client, "restore", did, headers=MANAGER)).status_code == 403
    assert (await _do(app_client, "restore", 999)).status_code == 404
    assert await _status(app_client, dev) == 401


@pytest.mark.parametrize("why", ["not removed", "not active", "added again"])
async def test_what_can_not_be_restored(app_client, db, why):
    owner, dev, did = await _setup(app_client)
    if why == "not removed":
        await _do(app_client, "lock", did)
    else:
        await _do(app_client, "revoke", did)
    if why == "not active":
        await db.execute(update(Employee).where(Employee.crm_employee_id == "EMP-1").values(status="disabled"))
        await db.commit()
    if why == "added again":
        await enroll(app_client, owner)
    r = await _do(app_client, "restore", did)
    assert r.status_code == 409 and why in r.json()["detail"]
    if why == "not removed":
        assert (await _state(app_client, dev))["state"] == "LOCKED"  # a refused restore opens nothing
    else:
        assert await _status(app_client, dev) == 401
