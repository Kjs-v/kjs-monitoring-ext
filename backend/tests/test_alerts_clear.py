"""Lock alerts clear when they are settled, and the CRM hears it at once (Employee Monitoring, step 1)."""

import json
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core import db as dbmod
from app.core.db import utcnow
from app.models import Alert, LockEvent, UnlockRequest
from app.services import crm_push
from app.services.lock_engine import escalate_pending
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, seed_people


async def _locked(client, reason="meeting"):
    await seed_people(client)
    owner = await make_admin(client)
    dev, _ = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(120))
    r = await client.post("/api/agent/lock-events", headers=dev,
                          json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    lock_id = r.json()["lock_event_id"]
    return owner, dev, lock_id, await _ask(client, dev, lock_id, reason)


async def _ask(client, dev, lock_id, reason="meeting"):
    r = await client.post("/api/agent/unlock-requests", headers=dev, json={"lock_event_id": lock_id, "reason_code": reason})
    assert r.status_code == 200, r.text
    return r.json()["unlock_request_id"]


async def _decide(client, owner, rid, decision):
    r = await client.post(f"/api/admin/unlock-requests/{rid}/decision", headers=owner, json={"decision": decision})
    return r


async def _escalate():
    async with dbmod.session_factory()() as db:
        for req in (await db.scalars(select(UnlockRequest).where(UnlockRequest.decision.is_(None)))).all():
            req.requested_at = utcnow() - timedelta(minutes=30)
        await db.commit()
        return await escalate_pending(db)


async def _open(client, owner):
    r = await client.get("/api/admin/alerts", headers=owner, params={"open_only": True})
    return sorted(a["type"] for a in r.json()["alerts"])


async def test_approving_clears_the_request_and_its_escalation(app_client):
    owner, _, _, rid = await _locked(app_client)
    await _escalate()
    assert await _open(app_client, owner) == ["lock.escalated", "lock.requested"]
    assert (await _decide(app_client, owner, rid, "approved")).status_code == 200
    assert await _open(app_client, owner) == []


async def test_a_rejection_shows_until_the_person_asks_again_or_is_unlocked(app_client):
    owner, dev, lock_id, rid = await _locked(app_client)
    await _escalate()
    await _decide(app_client, owner, rid, "rejected")
    assert await _open(app_client, owner) == ["lock.rejected"]
    again = await _ask(app_client, dev, lock_id, "power_cut")
    assert await _open(app_client, owner) == ["lock.requested"]
    await _decide(app_client, owner, again, "approved")
    assert await _open(app_client, owner) == []


@pytest.mark.parametrize("rejected_first", [False, True])
async def test_checking_out_closes_the_waiting_request_and_its_alerts(app_client, check_out_unlocks, rejected_first):
    owner, dev, lock_id, rid = await _locked(app_client)
    if rejected_first:
        await _decide(app_client, owner, rid, "rejected")
    else:
        await _escalate()
    await crm_event(app_client, "EMP-1", "punch_out")
    assert (await app_client.get("/api/agent/state", headers=dev)).json()["state"] == "OFF_DUTY"
    assert await _open(app_client, owner) == []
    r = await app_client.get("/api/admin/unlock-requests", headers=owner)
    assert r.json()["requests"] == []
    assert await _escalate() == 0  # nobody is chased about it later
    late = await _decide(app_client, owner, rid, "rejected")
    assert late.status_code == 409
    async with dbmod.session_factory()() as db:
        assert (await db.get(LockEvent, lock_id)).status == "released"  # a late "reject" never locks it again


async def test_one_locks_alerts_do_not_clear_another_locks(app_client):
    owner, dev, lock_id, rid = await _locked(app_client)
    async with dbmod.session_factory()() as db:
        first = await db.get(LockEvent, lock_id)
        other = LockEvent(device_id=first.device_id, closed_at=ago(90), reopened_at=ago(60), working_gap_min=30, status="locked")
        db.add(other)
        await db.commit()
        other_id = other.id
    await _ask(app_client, dev, other_id)
    await _decide(app_client, owner, rid, "approved")
    async with dbmod.session_factory()() as db:
        still = (await db.scalars(select(Alert).where(Alert.resolved_at.is_(None)))).all()
    assert [a.data["lock_event_id"] for a in still] == [other_id]


async def test_the_crm_hears_a_cleared_alert_at_once(app_client):
    bodies = []

    def crm(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})
    crm_push.set_transport(httpx.MockTransport(crm))
    try:
        owner, _, _, rid = await _locked(app_client)
        await crm_push.wait_for_pushes()
        new = [a for b in bodies for a in b["alerts"]]
        assert [a["resolved_at"] for a in new] == [None]
        bodies.clear()
        await _decide(app_client, owner, rid, "approved")
        await crm_push.wait_for_pushes()
        cleared = [a for b in bodies for a in b["alerts"]]
        assert [a["type"] for a in cleared] == ["lock.requested"] and cleared[0]["resolved_at"]
    finally:
        crm_push.set_transport(None)


async def test_a_request_of_a_lock_that_is_over_is_never_decided_or_escalated(app_client):
    """Review: left waiting by an older check-out (before requests were closed there), or a race with one."""
    owner, _, lock_id, rid = await _locked(app_client)
    async with dbmod.session_factory()() as db:
        (await db.get(LockEvent, lock_id)).status = "released"
        await db.commit()
    for decision in ("rejected", "approved"):
        assert (await _decide(app_client, owner, rid, decision)).status_code == 409
    assert await _escalate() == 0
    async with dbmod.session_factory()() as db:
        assert (await db.get(LockEvent, lock_id)).status == "released"


async def test_closing_a_request_at_check_out_is_in_the_audit_log(app_client, check_out_unlocks):
    owner, _, lock_id, rid = await _locked(app_client)
    await crm_event(app_client, "EMP-1", "punch_out")
    rows = (await app_client.get("/api/admin/audit-log", headers=owner)).json()
    assert "unlock_released" in json.dumps(rows)


async def test_the_crm_catch_up_also_lists_alerts_cleared_since(app_client):
    owner, _, _, rid = await _locked(app_client)
    async with dbmod.session_factory()() as db:
        a = await db.scalar(select(Alert).where(Alert.type == "lock.requested"))
        a.created_at = ago(60)
        await db.commit()
    since = {"since": ago(5).isoformat()}
    assert (await app_client.get("/api/crm/alerts", headers=CRM_HEADERS, params=since)).json()["alerts"] == []
    await _decide(app_client, owner, rid, "approved")
    rows = (await app_client.get("/api/crm/alerts", headers=CRM_HEADERS, params=since)).json()["alerts"]
    assert [r["type"] for r in rows] == ["lock.requested"] and rows[0]["resolved_at"]
