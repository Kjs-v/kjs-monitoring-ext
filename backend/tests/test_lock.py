from datetime import timedelta

from sqlalchemy import select

from app.core.db import utcnow
from app.models import Alert, LockEvent, UnlockRequest
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


async def _setup(client, punch_in_minutes_ago=120):
    await seed_people(client)
    owner = await make_admin(client)
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(punch_in_minutes_ago))
    return owner, dev, reg


async def _report_gap(client, dev, closed_min_ago, reopened_min_ago=0, payload=None):
    payload = payload or {"closed_at": ago(closed_min_ago).isoformat(), "reopened_at": ago(reopened_min_ago).isoformat()}
    r = await client.post("/api/agent/lock-events", headers=dev, json=payload)
    assert r.status_code == 200, r.text
    return {**r.json(), "_payload": payload}


async def _state(client, dev):
    return (await client.get("/api/agent/state", headers=dev)).json()


async def test_short_gap_does_not_lock(app_client):
    _, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 15)
    assert d["action"] == "none" and d["reason"] == "below_threshold"


async def test_long_working_gap_locks_and_admin_approves(app_client, db):
    owner, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 25)
    assert d["action"] == "lock" and d["working_gap_min"] >= 24.9
    assert "meeting" in d["reasons"] and "20 minutes" in d["message"]
    st = await _state(app_client, dev)
    assert st["state"] == "LOCKED" and st["lock_event_id"] == d["lock_event_id"]

    # Retrying the same report, or an overlapping one, returns the same lock.
    again = await _report_gap(app_client, dev, 0, payload=d["_payload"])
    assert again["action"] == "lock" and again["lock_event_id"] == d["lock_event_id"] and again["reason"] == "duplicate"
    overlap = await _report_gap(app_client, dev, 24)
    assert overlap["lock_event_id"] == d["lock_event_id"]

    r = await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "not-a-reason"}
    )
    assert r.status_code == 422
    r = await app_client.post(
        "/api/agent/unlock-requests",
        headers=dev,
        json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting", "reason_text": "client call"},
    )
    assert r.status_code == 200
    req_id = r.json()["unlock_request_id"]

    pending = (await app_client.get("/api/admin/unlock-requests", headers=owner)).json()["requests"]
    assert [p["id"] for p in pending] == [req_id] and pending[0]["reason_text"] == "client call"
    assert any(a["type"] == "lock.requested" for a in (await app_client.get("/api/admin/alerts", headers=owner)).json()["alerts"])

    r = await app_client.post(f"/api/admin/unlock-requests/{req_id}/decision", headers=owner, json={"decision": "approved"})
    assert r.status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"
    le = await db.get(LockEvent, d["lock_event_id"])
    assert le.status == "approved" and le.unlocked_at is not None
    r = await app_client.post(f"/api/admin/unlock-requests/{req_id}/decision", headers=owner, json={"decision": "approved"})
    assert r.status_code == 409


async def test_gap_covering_lunch_break_does_not_lock(app_client):
    _, dev, _ = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", ago(40), break_type="lunch")
    await crm_event(app_client, "EMP-1", "break_end", ago(15))
    d = await _report_gap(app_client, dev, 45)  # 45 min closed, 25 of them on lunch -> 20 working min
    assert d["action"] == "none" and d["reason"] == "gap_outside_working_time"


async def test_break_known_only_to_crm_is_fetched_before_deciding(app_client):
    """The break hasn't been polled yet; the fresh per-employee poll finds it."""
    _, dev, _ = await _setup(app_client)
    app_client.fake_crm.add("EMP-1", "break_start", ago(40), "lunch")
    app_client.fake_crm.add("EMP-1", "break_end", ago(10))
    d = await _report_gap(app_client, dev, 45)
    assert d["action"] == "none"


async def test_gap_while_off_duty_now_is_recorded_not_locked(app_client, db):
    _, dev, _ = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "punch_out", ago(2))
    d = await _report_gap(app_client, dev, 60)
    assert d["action"] == "none" and d["reason"] == "not_working_now"
    le = await db.scalar(select(LockEvent))
    assert le.status == "recorded" and float(le.working_gap_min) >= 57


async def test_crm_down_skips_lock_by_default(app_client):
    _, dev, _ = await _setup(app_client)
    app_client.fake_crm.fail = True
    d = await _report_gap(app_client, dev, 30)
    assert d["action"] == "none" and d["reason"] == "crm_unreachable"


async def test_lock_disabled_for_one_employee_via_config(app_client, config_path):
    text = config_path.read_text(encoding="utf-8").replace(
        "  employees: {}", "  employees:\n    EMP-1:\n      lock:\n        enabled: false"
    )
    config_path.write_text(text, encoding="utf-8")
    from app.core.runtime_config import get_runtime_config

    get_runtime_config().load()
    _, dev, reg = await _setup(app_client)
    d = await _report_gap(app_client, dev, 60)
    assert d["reason"] == "lock_disabled"


async def test_reject_keeps_locked_and_allows_new_request(app_client):
    owner, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 30)
    r = await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "other"}
    )
    rid = r.json()["unlock_request_id"]
    r = await app_client.post(
        f"/api/admin/unlock-requests/{rid}/decision", headers=owner, json={"decision": "rejected", "comment": "Talk to HR"}
    )
    assert r.status_code == 200
    st = await _state(app_client, dev)
    assert st["state"] == "LOCKED" and st["lock_status"] == "rejected"
    r = await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "power_cut"}
    )
    assert r.status_code == 200 and r.json()["unlock_request_id"] != rid


async def test_crm_decision_by_manager_only(app_client):
    _, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 30)
    rid = (
        await app_client.post(
            "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
        )
    ).json()["unlock_request_id"]
    r = await app_client.get("/api/crm/unlock-requests", params={"manager_id": "MGR-1"}, headers=CRM_HEADERS)
    assert [x["id"] for x in r.json()["requests"]] == [rid]
    r = await app_client.post(
        f"/api/crm/unlock-requests/{rid}/decision", headers={**CRM_HEADERS, "X-Actor": "EMP-3"}, json={"decision": "approved"}
    )
    assert r.status_code == 403
    r = await app_client.post(
        f"/api/crm/unlock-requests/{rid}/decision", headers={**CRM_HEADERS, "X-Actor": "MGR-1"}, json={"decision": "approved"}
    )
    assert r.status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"


async def test_crm_asks_only_for_requests_decided_since(app_client):
    _, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 30)
    rid = (
        await app_client.post(
            "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
        )
    ).json()["unlock_request_id"]
    await app_client.post(
        f"/api/crm/unlock-requests/{rid}/decision", headers={**CRM_HEADERS, "X-Actor": "MGR-1"}, json={"decision": "approved"}
    )

    async def ids(**params):
        r = await app_client.get("/api/crm/unlock-requests", params={"status": "approved", **params}, headers=CRM_HEADERS)
        assert r.status_code == 200, r.text
        return [x["id"] for x in r.json()["requests"]]

    at = utcnow()
    assert await ids() == [rid]  # without since: as before
    assert await ids(since=(at - timedelta(hours=1)).isoformat()) == [rid]
    assert await ids(since=(at + timedelta(hours=1)).isoformat()) == []
    r = await app_client.get(
        "/api/crm/unlock-requests", params={"status": "approved", "since": "2026-01-01T00:00:00"}, headers=CRM_HEADERS
    )
    assert r.status_code == 422  # a time without its zone is refused


async def test_manager_admin_cannot_approve_other_team(app_client):
    _, dev, _ = await _setup(app_client)
    other_mgr = await make_admin(app_client, role="manager", email="m3@test.local", crm_employee_id="EMP-3")
    d = await _report_gap(app_client, dev, 30)
    rid = (
        await app_client.post(
            "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
        )
    ).json()["unlock_request_id"]
    r = await app_client.post(f"/api/admin/unlock-requests/{rid}/decision", headers=other_mgr, json={"decision": "approved"})
    assert r.status_code == 403


async def test_break_does_not_unlock_but_punch_out_releases(app_client, check_out_unlocks):
    _, dev, _ = await _setup(app_client)
    await _report_gap(app_client, dev, 30)
    await crm_event(app_client, "EMP-1", "break_start", break_type="tea")
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    await crm_event(app_client, "EMP-1", "break_end")
    await crm_event(app_client, "EMP-1", "punch_out")
    assert (await _state(app_client, dev))["state"] == "OFF_DUTY"


async def test_escalation_to_backup_approver(app_client, db):
    _, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 30)
    await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
    )
    req = await db.scalar(select(UnlockRequest))
    req.requested_at = utcnow() - timedelta(minutes=11)
    await db.commit()
    from app.services.lock_engine import escalate_pending

    assert await escalate_pending(db) == 1
    await db.refresh(req)
    from app.models import Employee

    backup = await db.scalar(select(Employee).where(Employee.crm_employee_id == "HR-1"))
    assert req.approver_id == backup.id and req.escalated_at is not None
    assert await db.scalar(select(Alert).where(Alert.type == "lock.escalated"))


async def test_future_or_inverted_times_rejected(app_client):
    _, dev, _ = await _setup(app_client)
    r = await app_client.post(
        "/api/agent/lock-events", headers=dev, json={"closed_at": now().isoformat(), "reopened_at": ago(5).isoformat()}
    )
    assert r.status_code == 400


async def _idle(client, dev, minutes):
    return await _report_gap(
        client, dev, 0, payload={"closed_at": ago(minutes).isoformat(), "reopened_at": now().isoformat(), "kind": "idle"}
    )


async def test_idle_locks_until_an_admin_approves(app_client, monkeypatch):
    from app.core.runtime_config import get_runtime_config

    owner, dev, _ = await _setup(app_client)
    monkeypatch.setattr(get_runtime_config().config.lock, "idle_lock_min", 0)
    get_runtime_config()._effective_cache.clear()
    assert (await _idle(app_client, dev, 30))["reason"] == "lock_disabled"
    monkeypatch.setattr(get_runtime_config().config.lock, "idle_lock_min", 15)
    get_runtime_config()._effective_cache.clear()
    assert (await _state(app_client, dev))["config"]["lock"]["idle_lock_min"] == 15
    assert (await _idle(app_client, dev, 10))["action"] == "none"
    d = await _idle(app_client, dev, 15)
    assert d["action"] == "lock" and "15 minutes" in d["message"] and "mouse" in d["message"]
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    await crm_event(app_client, "EMP-1", "break_start", now(), "lunch")
    assert (await _state(app_client, dev))["state"] == "LOCKED"  # a break does not open it
    await crm_event(app_client, "EMP-1", "break_end", now())
    r = await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
    )
    r = await app_client.post(
        f"/api/admin/unlock-requests/{r.json()['unlock_request_id']}/decision", headers=owner, json={"decision": "approved"}
    )
    assert r.status_code == 200
    assert (await _state(app_client, dev))["state"] == "WORKING"


async def test_idle_on_a_break_does_not_lock(app_client, monkeypatch):
    from app.core.runtime_config import get_runtime_config

    _, dev, _ = await _setup(app_client)
    monkeypatch.setattr(get_runtime_config().config.lock, "idle_lock_min", 15)
    get_runtime_config()._effective_cache.clear()
    await crm_event(app_client, "EMP-1", "break_start", ago(20), "lunch")
    assert (await _idle(app_client, dev, 16))["action"] == "none"


async def test_admin_only_checking_out_and_in_again_never_unlocks(app_client):
    owner, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 30)
    await crm_event(app_client, "EMP-1", "punch_out")
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    await crm_event(app_client, "EMP-1", "punch_in", now() + timedelta(seconds=1))
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    r = await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "meeting"}
    )
    r = await app_client.post(
        f"/api/admin/unlock-requests/{r.json()['unlock_request_id']}/decision", headers=owner, json={"decision": "approved"}
    )
    assert r.status_code == 200
    assert (await _state(app_client, dev))["state"] != "LOCKED"
