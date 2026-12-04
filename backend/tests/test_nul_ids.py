"""An employee id with a NUL in it is "not found", never a 500 (Postgres can't hold a NUL in text).

conftest makes the test database refuse a NUL as Postgres does, so on the old code every case here failed."""

import uuid

import pytest

from tests.conftest import CRM_HEADERS, make_admin, now, seed_people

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
