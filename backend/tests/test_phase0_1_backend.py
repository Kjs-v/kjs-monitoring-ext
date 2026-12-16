"""Phase 0 and Phase 1 backend fixes (docs/FIX_PLAN.md): O1, O19, O13, O18, M7, O16, O11, O12, O17."""

import struct
import zlib

import pytest
from sqlalchemy import select

from app.core import db as dbmod
from app.core.runtime_config import get_runtime_config
from app.core.settings import Settings
from app.models import Alert, CrmEvent, CrmSyncState, Device, Employee, LockEvent, UnlockRequest, WorkSession
from app.services.crm_client import CrmEmployee, CrmError
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


async def _locked(client, request=True):
    """EMP-1 checked in, laptop locked (and an unlock asked for)."""
    await seed_people(client)
    owner = await make_admin(client)
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(120))
    r = await client.post("/api/agent/lock-events", headers=dev,
                          json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    assert r.json()["action"] == "lock", r.text
    lock_id, req_id = r.json()["lock_event_id"], None
    if request:
        r = await client.post("/api/agent/unlock-requests", headers=dev,
                              json={"lock_event_id": lock_id, "reason_code": "meeting"})
        assert r.status_code == 200, r.text
        req_id = r.json()["unlock_request_id"]
    return owner, dev, reg, lock_id, req_id


async def _nothing_left_open(device_id: int) -> None:
    async with dbmod.session_factory()() as db:
        d = await db.get(Device, device_id)
        assert d.revoked_at is not None and d.state == "OFF_DUTY"
        locks = (await db.scalars(select(LockEvent).where(LockEvent.device_id == device_id))).all()
        assert locks and {le.status for le in locks} == {"released"}
        reqs = (await db.scalars(select(UnlockRequest))).all()
        assert reqs and all(r.decision == "released" for r in reqs)
        assert (await db.scalars(select(Alert).where(Alert.device_id == device_id, Alert.resolved_at.is_(None)))).all() == []


# ---- O1 ---------------------------------------------------------------------------------------------------------
def test_without_env_it_is_prod_and_refuses_the_dev_secrets(monkeypatch):
    monkeypatch.delenv("ENV", raising=False)
    s = Settings(_env_file=None)  # backend/.env (ENV=dev) is for a developer's machine only
    assert s.env == "prod"
    with pytest.raises(RuntimeError, match="jwt_secret"):
        s.check_production_secrets()


def test_tests_and_dev_still_start(monkeypatch):
    Settings().check_production_secrets()  # conftest: ENV=test
    monkeypatch.setenv("ENV", "dev")
    Settings(_env_file=None).check_production_secrets()


# ---- O19 --------------------------------------------------------------------------------------------------------
async def test_an_owner_cannot_approve_their_own_unlock(app_client):
    owner, _, _, _, req_id = await _locked(app_client)
    me = await make_admin(app_client, role="owner", email="asha@test.local", crm_employee_id="EMP-1")
    r = await app_client.post(f"/api/admin/unlock-requests/{req_id}/decision", headers=me, json={"decision": "approved"})
    assert r.status_code == 403
    r = await app_client.post(f"/api/admin/unlock-requests/{req_id}/decision", headers=owner, json={"decision": "approved"})
    assert r.status_code == 200


async def test_in_the_crm_nobody_approves_their_own_unlock(app_client):
    _, _, _, _, req_id = await _locked(app_client)
    # EMP-1 made their own backup approver in the CRM, and linked to an owner account here
    r = await app_client.post("/api/dev/crm/employees", json=[
        {"employee_id": "EMP-1", "name": "Asha", "department": "Engineering", "manager_id": "MGR-1",
         "backup_approver_id": "EMP-1"}])
    assert r.status_code == 200
    await make_admin(app_client, role="owner", email="asha@test.local", crm_employee_id="EMP-1")
    path = f"/api/crm/unlock-requests/{req_id}/decision"
    r = await app_client.post(path, headers={**CRM_HEADERS, "X-Actor": "EMP-1"}, json={"decision": "approved"})
    assert r.status_code == 403
    r = await app_client.post(path, headers={**CRM_HEADERS, "X-Actor": "MGR-1"}, json={"decision": "approved"})
    assert r.status_code == 200


# ---- O13 --------------------------------------------------------------------------------------------------------
def _png_header(width: int, height: int) -> bytes:
    """A PNG that declares a huge picture in a few bytes (no pixel data)."""
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(b"")) + chunk(b"IEND", b"")


@pytest.mark.parametrize("size", [(12000, 12000), (8000, 7000)])  # past Pillow's own limit, and just past ours
async def test_a_picture_too_big_to_decode_is_refused(app_client, size):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    data = _png_header(*size)
    assert len(data) < 200
    r = await app_client.post("/api/agent/screenshots", headers=dev, data={"taken_at": ago(1).isoformat()},
                              files={"file": ("s.png", data, "image/png")})
    assert r.status_code == 422, r.text


def test_the_size_is_checked_before_decoding(monkeypatch, tmp_path):
    from PIL import ImageFile

    from app.services import screenshots

    def never(self, *a, **k):
        raise AssertionError("decoded")

    monkeypatch.setattr(ImageFile.ImageFile, "load", never)
    with pytest.raises(screenshots.ScreenshotRejected, match="too large"):
        screenshots._process_and_write(_png_header(8000, 7000), 1920, 70, tmp_path, tmp_path / "a", tmp_path / "b")


# ---- O18 --------------------------------------------------------------------------------------------------------
async def test_alerts_since_needs_a_time_zone(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    for path, headers in (("/api/admin/alerts", owner), ("/api/crm/alerts", CRM_HEADERS)):
        r = await app_client.get(path, headers=headers, params={"since": "2026-12-01T10:00:00"})
        assert r.status_code == 422, (path, r.text)
        r = await app_client.get(path, headers=headers, params={"since": "2026-12-01T10:00:00+05:30"})
        assert r.status_code == 200, (path, r.text)


# ---- M7 ---------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("bad", ["{treshold}", "a lone { brace", "{0}", "{threshold.nope}"])
async def test_a_message_that_cannot_be_filled_in_is_refused(app_client, config_path, bad):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    good, version = config_path.read_text(encoding="utf-8"), get_runtime_config().version
    line = '  idle_message: "No mouse or keyboard use for {threshold} minutes. Ask your admin to approve the unlock."'
    assert line in good
    texts = [
        good.replace(line, f'  idle_message: "{bad}"'),
        good.replace("  departments: {}", f'  departments:\n    Sales:\n      lock:\n        message: "{bad}"'),
    ]
    for text in texts:
        assert text != good
        r = await app_client.put("/api/admin/config", json={"yaml": text}, headers=owner)
        assert r.status_code == 422, r.text
        r = await app_client.post("/api/admin/config/validate", json={"yaml": text}, headers=owner)
        assert r.json()["valid"] is False
    assert config_path.read_text(encoding="utf-8") == good and get_runtime_config().version == version
    assert (await app_client.get("/api/agent/state", headers=dev)).status_code == 200


async def test_braces_written_twice_are_fine(app_client, config_path):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    text = config_path.read_text(encoding="utf-8").replace(
        "  idle_message: \"No mouse", "  idle_message: \"{{IT}} {threshold} No mouse", 1)
    r = await app_client.put("/api/admin/config", json={"yaml": text}, headers=owner)
    assert r.status_code == 200, r.text
    assert get_runtime_config().config.agent_payload()["lock"]["idle_message"].startswith("{IT} ")


@pytest.mark.parametrize("bad", ["{limt}", "a lone { brace", "{0}", "{threshold}"])
async def test_a_daily_idle_message_that_cannot_be_filled_in_is_refused(app_client, config_path, bad):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    good, version = config_path.read_text(encoding="utf-8"), get_runtime_config().version
    line = '  idle_daily_message: "Your idle time today is over {limit} minutes. Ask your admin to approve the unlock."'
    assert line in good
    text = good.replace(line, f'  idle_daily_message: "{bad}"')
    r = await app_client.put("/api/admin/config", json={"yaml": text}, headers=owner)
    assert r.status_code == 422, r.text
    assert config_path.read_text(encoding="utf-8") == good and get_runtime_config().version == version
    ok = good.replace(line, '  idle_daily_message: "{{IT}}: over {limit} minutes idle today."')
    assert (await app_client.put("/api/admin/config", json={"yaml": ok}, headers=owner)).status_code == 200


# ---- O16 --------------------------------------------------------------------------------------------------------
async def test_removing_a_locked_laptop_on_the_dashboard_closes_everything(app_client):
    owner, _, reg, _, _ = await _locked(app_client)
    async with dbmod.session_factory()() as db:
        assert (await db.scalars(select(Alert).where(Alert.resolved_at.is_(None)))).all()  # lock.requested
        db.add(Alert(type="agent.offline", device_id=reg["device_id"]))
        await db.commit()
    r = await app_client.post(f"/api/admin/devices/{reg['device_id']}/revoke", headers=owner)
    assert r.status_code == 200
    await _nothing_left_open(reg["device_id"])
    assert (await app_client.get("/api/admin/unlock-requests", headers=owner)).json()["requests"] == []


async def test_a_person_who_left_the_crm_has_their_locked_laptop_closed_too(app_client):
    _, _, reg, _, _ = await _locked(app_client)
    r = await app_client.post("/api/crm/employees/push", headers=CRM_HEADERS, json={"employees": [
        {"employee_id": "EMP-1", "name": "Asha", "manager_id": "MGR-1", "status": "exited"}]})
    assert r.status_code == 200
    await _nothing_left_open(reg["device_id"])


# ---- O11 --------------------------------------------------------------------------------------------------------
async def test_a_batch_sent_again_is_stored_once(app_client):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, _ = await enroll(app_client, owner)
    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    batch = [
        {"source": "web", "started_at": ago(10).isoformat(), "ended_at": ago(8).isoformat(), "domain": "a.com",
         "window_title": "A"},
        {"source": "web", "started_at": ago(8).isoformat(), "ended_at": ago(6).isoformat(), "domain": "b.com"},
        {"source": "app", "started_at": ago(10).isoformat(), "ended_at": ago(6).isoformat(), "app_name": "chrome.exe"},
    ]
    r = await app_client.post("/api/agent/events", headers=dev, json={"events": batch})
    assert r.json()["stored"] == 3
    # The extension did not get the ack: the whole batch again, then a part of it in another chunk
    assert (await app_client.post("/api/agent/events", headers=dev, json={"events": batch})).json()["stored"] == 0
    assert (await app_client.post("/api/agent/events", headers=dev, json={"events": batch[1:2]})).json()["stored"] == 0
    async with dbmod.session_factory()() as db:
        from app.models import ActivityEvent

        assert len((await db.scalars(select(ActivityEvent))).all()) == 3


# ---- O12 --------------------------------------------------------------------------------------------------------
async def test_no_database_connection_is_held_while_the_crm_answers(app_client):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(120))
    fake, held = app_client.fake_crm, []
    real = fake.attendance_for

    async def attendance_for(*a, **k):
        held.append(dbmod.get_engine().pool.checkedout())
        return await real(*a, **k)

    fake.attendance_for = attendance_for
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    assert r.json()["action"] == "lock", r.text
    assert held == [0]


async def test_a_crm_that_does_not_answer_still_decides_as_before(app_client):
    await seed_people(app_client)
    dev, _ = await enroll(app_client, await make_admin(app_client))
    await crm_event(app_client, "EMP-1", "punch_in", ago(120))
    app_client.fake_crm.fail = True
    r = await app_client.post("/api/agent/lock-events", headers=dev,
                              json={"closed_at": ago(30).isoformat(), "reopened_at": ago(0).isoformat()})
    assert r.json()["reason"] == "crm_unreachable"


# ---- O17 --------------------------------------------------------------------------------------------------------
async def test_check_ins_of_someone_not_known_yet_are_kept_and_applied_in_order(app_client, monkeypatch):
    await seed_people(app_client)
    fake = app_client.fake_crm
    fake.people.append(CrmEmployee(employee_id="NEW-7", name="New Joiner"))

    async def down():
        raise CrmError("employee list down")

    monkeypatch.setattr(fake, "employees", down)  # the attendance feed works, the employee list does not
    fake.add("NEW-7", "punch_in", ago(50))
    fake.add("NEW-7", "break_start", ago(40), "lunch")
    fake.add("NEW-7", "break_end", ago(20))
    r = await app_client.post("/api/crm/attendance/sync-now", headers=CRM_HEADERS)
    assert r.status_code == 200
    async with dbmod.session_factory()() as db:
        assert await db.scalar(select(Employee).where(Employee.crm_employee_id == "NEW-7")) is None
        kept = (await db.scalars(select(CrmEvent).where(CrmEvent.crm_employee_id == "NEW-7"))).all()
        assert len(kept) == 3 and all(e.applied_at is None for e in kept)
        assert (await db.get(CrmSyncState, "attendance")).cursor == str(len(fake.events))  # not held back

    monkeypatch.undo()
    r = await app_client.post("/api/dev/crm/employees", json=[])  # the next employee sync learns them
    assert r.status_code == 200
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "NEW-7"))
        sessions = (await db.scalars(select(WorkSession).where(WorkSession.employee_id == emp.id))).all()
        assert len(sessions) == 1 and sessions[0].punch_out_at is None
        from app.models import Break

        breaks = (await db.scalars(select(Break).where(Break.work_session_id == sessions[0].id))).all()
        assert len(breaks) == 1 and breaks[0].end_at is not None  # in order: the break ended after it started
        kept = (await db.scalars(select(CrmEvent).where(CrmEvent.crm_employee_id == "NEW-7"))).all()
        assert all(e.applied_at is not None for e in kept)

    # Seen again (poll from the start, push): never applied twice
    async with dbmod.session_factory()() as db:
        (await db.get(CrmSyncState, "attendance")).cursor = None
        await db.commit()
    assert (await app_client.post("/api/crm/attendance/sync-now", headers=CRM_HEADERS)).status_code == 200
    async with dbmod.session_factory()() as db:
        assert len((await db.scalars(select(WorkSession).where(WorkSession.employee_id == emp.id))).all()) == 1


async def test_the_state_of_a_known_person_is_unchanged(app_client):
    await seed_people(app_client)
    await crm_event(app_client, "EMP-1", "punch_in", ago(5))
    async with dbmod.session_factory()() as db:
        ev = await db.scalar(select(CrmEvent).where(CrmEvent.crm_employee_id == "EMP-1"))
        assert ev.applied_at is not None and ev.applied_at <= now()
