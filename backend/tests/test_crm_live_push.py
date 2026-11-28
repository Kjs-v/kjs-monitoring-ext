"""Monitoring tells the CRM at once when an alert, a laptop's state or an unlock request changes."""

import json

import httpx
import pytest

from app.services import crm_push
from tests.conftest import ago, crm_event, enroll, make_admin, seed_people


class FakeCrm:
    def __init__(self, fail: bool = False):
        self.bodies: list[dict] = []
        self.fail = fail

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.fail:
            raise httpx.ConnectError("crm down")
        assert request.url.path.endswith("/api/monitoring/push")
        self.bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"ok": True})

    def all(self, key: str) -> list[dict]:
        return [x for b in self.bodies for x in b[key]]


@pytest.fixture
def crm():
    def start(fail: bool = False) -> FakeCrm:
        fake = FakeCrm(fail)
        crm_push.set_transport(httpx.MockTransport(fake))
        return fake
    yield start
    crm_push.set_transport(None)


async def _lock_and_request(client):
    await seed_people(client)
    owner = await make_admin(client)
    dev, _ = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(120))
    r = await client.post("/api/agent/lock-events", headers=dev,
                          json={"closed_at": ago(25).isoformat(), "reopened_at": ago(0).isoformat()})
    lock_id = r.json()["lock_event_id"]
    r = await client.post("/api/agent/unlock-requests", headers=dev,
                          json={"lock_event_id": lock_id, "reason_code": "meeting", "reason_text": "client call"})
    return owner, dev, r.json()["unlock_request_id"]


async def test_a_state_change_is_pushed_at_once(app_client, crm):
    fake = crm()
    await seed_people(app_client)
    await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(5))
    await crm_push.wait_for_pushes()
    assert {"employee_id": "EMP-1", "state": "WORKING"} in [
        {k: d[k] for k in ("employee_id", "state")} for d in fake.all("devices")]


async def test_a_lock_and_its_unlock_request_are_pushed_with_the_crm_ids(app_client, crm):
    fake = crm()
    owner, _, req_id = await _lock_and_request(app_client)
    await crm_push.wait_for_pushes()
    assert "LOCKED" in [d["state"] for d in fake.all("devices") if d["employee_id"] == "EMP-1"]
    alert = next(a for a in fake.all("alerts") if a["type"] == "lock.requested")
    assert alert["employee_id"] == "EMP-1" and alert["name"] == "Asha"
    assert alert["data"]["unlock_request_id"] == req_id and alert["created_at"]
    assert {"id": req_id, "employee_id": "EMP-1", "decision": None} in fake.all("unlock_requests")

    fake.bodies.clear()
    await app_client.post(f"/api/admin/unlock-requests/{req_id}/decision", headers=owner, json={"decision": "approved"})
    await crm_push.wait_for_pushes()
    assert {"id": req_id, "employee_id": "EMP-1", "decision": "approved"} in fake.all("unlock_requests")
    assert "WORKING" in [d["state"] for d in fake.all("devices")]


async def test_nothing_is_pushed_when_nothing_the_crm_shows_changed(app_client, crm):
    fake = crm()
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    await crm_push.wait_for_pushes()
    fake.bodies.clear()
    r = await app_client.post("/api/agent/heartbeat", headers=dev, json={"tray_alive": True})
    assert r.status_code in (200, 204), r.text  # a heartbeat moves last_seen only
    await crm_push.wait_for_pushes()
    assert fake.all("devices") == [] and fake.all("alerts") == []


async def test_a_crm_that_is_down_never_breaks_our_own_work(app_client, crm):
    crm(fail=True)
    owner, dev, req_id = await _lock_and_request(app_client)  # every step still works
    await crm_push.wait_for_pushes()
    r = await app_client.get("/api/admin/unlock-requests", headers=owner)
    assert [x["id"] for x in r.json()["requests"]] == [req_id]


async def test_no_push_in_fake_crm_mode(app_client):
    crm_push.set_transport(None)
    assert not crm_push.configured()  # tests and development run CRM_MODE=fake
