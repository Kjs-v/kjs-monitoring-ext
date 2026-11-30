"""Found in the two-app run: a punch right after another one left the laptop in the old state for good."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core import db as dbmod
from app.models import Device
from app.services.crm_client import get_crm_client
from app.services.crm_sync import poll_attendance
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


async def _push(client, *events):
    r = await client.post("/api/crm/attendance/push", headers=CRM_HEADERS, json={"changes": [
        {"id": i, "employee_id": "EMP-1", "event": e, "at": at.isoformat()} for i, e, at in events]})
    assert r.status_code == 200, r.text


async def _state(client, dev):
    return (await client.get("/api/agent/state", headers=dev)).json()["state"]


@pytest.mark.parametrize("first, second, want", [
    ("punch_in", "punch_out", "OFF_DUTY"), ("punch_out", "punch_in", "WORKING")])
async def test_a_punch_stored_a_moment_in_the_future_still_counts(app_client, first, second, want):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    if first == "punch_out":
        await _push(app_client, ("0", "punch_in", ago(60)))
    await _push(app_client, ("1", first, now()))
    await _push(app_client, ("2", second, now() + timedelta(seconds=2)))  # the CRM moved it to keep the order
    assert await _state(app_client, dev) == want


async def test_every_poll_puts_a_wrong_state_right(app_client):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(30))
    await crm_event(app_client, "EMP-1", "punch_out", ago(5))
    async with dbmod.session_factory()() as db:
        (await db.scalar(select(Device))).state = "WORKING"
        await db.commit()
        assert await poll_attendance(db, get_crm_client())  # nothing new in it
    assert await _state(app_client, dev) == "OFF_DUTY"


async def test_a_poll_never_unlocks_a_laptop(app_client):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(120))
    await app_client.post("/api/agent/lock-events", headers=dev,
                          json={"closed_at": ago(25).isoformat(), "reopened_at": ago(0).isoformat()})
    async with dbmod.session_factory()() as db:
        assert await poll_attendance(db, get_crm_client())
    assert await _state(app_client, dev) == "LOCKED"
