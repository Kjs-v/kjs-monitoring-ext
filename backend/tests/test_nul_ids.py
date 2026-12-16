"""An employee id with a NUL in it is "not found", never a 500 (Postgres can't hold a NUL in text).

conftest makes the test database refuse a NUL as Postgres does, so on the old code every case here failed."""

import json
import uuid

import pytest

from app.core.text import db_text
from tests.conftest import CRM_HEADERS, ago, crm_event, make_admin, now, seed_people

BAD = "EMP-1\x00"
DAY = {"date": now().date().isoformat()}
RANGE = {"from": now().date().isoformat(), "to": now().date().isoformat()}
SHOT = f"screenshots/{uuid.uuid4()}/thumb"

ADMIN_GETS = [
    ("timeline", {"employee_id": BAD, **DAY}),
    ("open-items", {"employee_id": BAD, **DAY}),
    ("screenshots", {"employee_id": BAD, **DAY}),
    ("reports/daily", {"employee_id": BAD, **DAY}),
    ("reports/range", {"employee_id": BAD, **RANGE}),
    ("config/effective", {"employee_id": BAD}),
]
CRM_GETS = [
    ("reports/daily", {"employee_id": BAD, **DAY}),
    ("reports/range", {"employee_id": BAD, **RANGE}),
    ("unlock-requests", {"manager_id": BAD}),
    ("person-day", {"employee_id": BAD, **DAY}),
    ("open-items", {"employee_id": BAD, **DAY}),
    ("screenshots", {"employee_id": BAD, **DAY}),
    (SHOT, {"employee_id": BAD}),
]
ACTOR = {**CRM_HEADERS, "X-Actor": "HR-1"}  # linked to an owner account below


async def _owner(client) -> dict:
    await seed_people(client)
    return await make_admin(client, crm_employee_id="HR-1")


def _not_found(r) -> None:
    assert r.status_code == 404, r.text
    assert r.json()["detail"] == "employee not found"  # the bad id is not repeated back


@pytest.mark.parametrize(("path", "params"), ADMIN_GETS, ids=[p for p, _ in ADMIN_GETS])
async def test_admin_pages(app_client, path, params):
    owner = await _owner(app_client)
    _not_found(await app_client.get(f"/api/admin/{path}", params=params, headers=owner))


@pytest.mark.parametrize(("path", "params"), CRM_GETS, ids=["screenshot-image" if p == SHOT else p for p, _ in CRM_GETS])
async def test_crm_calls(app_client, path, params):
    await _owner(app_client)
    _not_found(await app_client.get(f"/api/crm/{path}", params=params, headers=ACTOR))


@pytest.mark.parametrize("prefix", ["/api/admin", "/api/crm"])
async def test_enroll_token(app_client, prefix):
    owner = await _owner(app_client)
    headers = owner if prefix == "/api/admin" else ACTOR
    _not_found(await app_client.post(f"{prefix}/enroll-tokens", json={"crm_employee_id": BAD}, headers=headers))


async def test_an_unknown_id_is_still_not_found(app_client):
    owner = await _owner(app_client)
    r = await app_client.get("/api/admin/reports/daily", params={"employee_id": "NOBODY", **DAY}, headers=owner)
    assert r.status_code == 404


async def test_a_real_id_still_works(app_client):
    owner = await _owner(app_client)
    r = await app_client.get("/api/admin/reports/daily", params={"employee_id": "EMP-1", **DAY}, headers=owner)
    assert r.status_code == 200, r.text


# ---- free text: a NUL or half an emoji is dropped, never a 500 (M8) ---------------------------------------------------
HALF = "\ud83d"  # the first half of an emoji, alone: not UTF-8


async def _post(client, url, body, headers=None):
    """json.dumps escapes a lone surrogate (httpx's own encoder can't send one)."""
    content = json.dumps(body).encode()
    return await client.post(url, content=content, headers={**(headers or {}), "Content-Type": "application/json"})


def test_db_text():
    assert db_text("a\x00b") == "ab"
    assert db_text(f"x{HALF}y") == "x?y"
    assert db_text("abc ", 2) == "ab" and db_text(" a ") == "a" and db_text("\x00") is None and db_text(None) is None


@pytest.mark.parametrize("bad", ["\x00", HALF], ids=["nul", "half-emoji"])
async def test_agent_and_admin_texts(app_client, bad):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    r = await app_client.post("/api/admin/enroll-tokens", json={"crm_employee_id": "EMP-1"}, headers=owner)
    r = await _post(app_client, "/api/agent/register",
                    {"enroll_token": r.json()["enroll_token"], "hostname": f"LAPTOP{bad}-1", "agent_version": f"1.0{bad}"})
    assert r.status_code == 200, r.text
    dev = {"Authorization": f"Device {r.json()['device_token']}"}
    r = await _post(app_client, "/api/agent/heartbeat", {"agent_version": f"1.1{bad}"}, dev)
    assert r.status_code == 200, r.text
    await crm_event(app_client, "EMP-1", "punch_in", ago(120))
    span = {"started_at": ago(10).isoformat(), "ended_at": ago(5).isoformat()}
    r = await _post(app_client, "/api/agent/events", {"events": [
        {"source": "app", **span, "app_name": f"ex{bad}cel.exe", "window_title": f"Book{bad}1"},
        {"source": "web", **span, "domain": f"a{bad}.com", "url": f"https://a.com/x{bad}y", "window_title": f"T{bad}"},
    ]}, dev)
    assert r.status_code == 200 and r.json()["stored"] == 2, r.text

    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    lock_id = r.json()["lock_event_id"]
    r = await _post(app_client, "/api/agent/unlock-requests",
                    {"lock_event_id": lock_id, "reason_code": "meeting", "reason_text": f"client{bad} call"}, dev)
    assert r.status_code == 200, r.text
    r = await _post(app_client, f"/api/admin/unlock-requests/{r.json()['unlock_request_id']}/decision",
                    {"decision": "rejected", "comment": f"no{bad}"}, owner)
    assert r.status_code == 200, r.text
    r = await _post(app_client, f"/api/crm/unlock-requests/{_req(r)}/decision",
                    {"decision": "approved", "comment": f"ok{bad}"}, {**CRM_HEADERS, "X-Actor": "MGR-1"})
    assert r.status_code == 409, r.text  # rejected is final until asked again; it got that far without a 500

    alert = (await app_client.get("/api/admin/alerts", headers=owner)).json()["alerts"][0]
    r = await _post(app_client, f"/api/admin/alerts/{alert['id']}/resolve", {"note": f"seen{bad}"}, owner)
    assert r.status_code == 200, r.text
    r = await _post(app_client, "/api/admin/auth/login", {"email": f"owner@test.local{bad}", "password": "wrong"})
    assert r.status_code == 401, r.text


def _req(r) -> int:
    return r.json()["id"]


async def test_an_id_with_half_an_emoji_is_not_found(app_client):
    owner = await _owner(app_client)
    _not_found(await _post(app_client, "/api/admin/enroll-tokens", {"crm_employee_id": f"EMP-1{HALF}"}, owner))


async def test_a_refused_half_emoji_is_a_422_not_a_500(app_client):
    """pydantic refuses it in a field with a length limit; the 422 repeats the input, escaped."""
    owner = await _owner(app_client)
    r = await _post(app_client, "/api/admin/enroll-tokens", {"crm_employee_id": "EMP-1", "valid_hours": f"1{HALF}"}, owner)
    assert r.status_code == 422 and "\\ud83d" in r.text


async def test_employee_by_crm_id_treats_half_an_emoji_as_not_found(db):
    from fastapi import HTTPException

    from app.api.common import employee_by_crm_id

    with pytest.raises(HTTPException) as e:
        await employee_by_crm_id(db, f"EMP-1{HALF}")
    assert e.value.status_code == 404 and e.value.detail == "employee not found"
