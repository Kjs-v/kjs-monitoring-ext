"""lock.idle_lock_always: no mouse or keyboard for idle_lock_min locks, whatever else is going on."""

import json

import httpx
import pytest
from sqlalchemy import select

from app.core.runtime_config import ConfigError, get_runtime_config
from app.models import Alert, AuditLog, LockEvent
from app.services.crm_client import CrmApiClient, CrmError, set_crm_client
from tests.conftest import ago, crm_event, enroll, now
from tests.test_lock import _idle, _report_gap, _setup, _state


def _always(monkeypatch, on=True, minutes=15):
    lock = get_runtime_config().config.lock
    monkeypatch.setattr(lock, "idle_lock_always", on)
    monkeypatch.setattr(lock, "idle_lock_min", minutes)
    get_runtime_config()._effective_cache.clear()


async def _approve(client, owner, dev, lock_event_id):
    r = await client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": lock_event_id, "reason_code": "other"}
    )
    assert r.status_code == 200, r.text
    rid = r.json()["unlock_request_id"]
    r = await client.post(f"/api/admin/unlock-requests/{rid}/decision", headers=owner, json={"decision": "approved"})
    assert r.status_code == 200, r.text


async def _gap_min(db, d) -> float:
    return float((await db.get(LockEvent, d["lock_event_id"])).working_gap_min)


async def test_off_unless_configured(app_client):
    _, dev, _ = await _setup(app_client)
    assert (await _state(app_client, dev))["config"]["lock"]["idle_lock_always"] is False


async def test_locks_on_a_break_and_only_an_admin_opens_it(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    assert (await _state(app_client, dev))["config"]["lock"]["idle_lock_always"] is True
    await crm_event(app_client, "EMP-1", "break_start", ago(30), "lunch")
    d = await _idle(app_client, dev, 16)
    assert (d["action"], d["reason"]) == ("lock", "locked")
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    assert await _gap_min(db, d) == 0  # a break is never reported as missing working time
    await _approve(app_client, owner, dev, d["lock_event_id"])
    assert (await _state(app_client, dev))["state"] == "BREAK"


async def test_locks_off_duty_and_never_counts_it_as_working_time(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    await crm_event(app_client, "EMP-1", "punch_out", ago(60))
    d = await _idle(app_client, dev, 20)
    assert (d["action"], d["reason"]) == ("lock", "locked")
    assert await _gap_min(db, d) == 0
    await _approve(app_client, owner, dev, d["lock_event_id"])
    assert (await _state(app_client, dev))["state"] == "OFF_DUTY"


async def test_locks_while_the_crm_is_down(app_client, monkeypatch):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    app_client.fake_crm.fail = True
    assert (await _idle(app_client, dev, 16))["reason"] == "locked"


async def test_the_closed_laptop_rule_is_unchanged(app_client, monkeypatch):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", ago(60), "lunch")
    d = await _report_gap(app_client, dev, 50)
    assert (d["action"], d["reason"]) == ("none", "gap_outside_working_time")


async def test_the_limit_and_the_off_switches_still_count(app_client, monkeypatch):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    assert (await _idle(app_client, dev, 13.5))["reason"] == "below_threshold"
    _always(monkeypatch, minutes=0)
    assert (await _idle(app_client, dev, 60))["reason"] == "lock_disabled"
    _always(monkeypatch)
    monkeypatch.setattr(get_runtime_config().config.lock, "enabled", False)
    get_runtime_config()._effective_cache.clear()
    assert (await _idle(app_client, dev, 60))["reason"] == "lock_disabled"


async def test_checking_out_never_unlocks_even_if_check_out_releases(app_client, monkeypatch, check_out_unlocks):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    assert (await _idle(app_client, dev, 16))["action"] == "lock"
    await crm_event(app_client, "EMP-1", "punch_out")
    assert (await _state(app_client, dev))["state"] == "LOCKED"


async def test_the_same_report_twice_is_one_lock_and_never_locks_again_after_approval(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    await crm_event(app_client, "EMP-1", "punch_out", ago(60))
    d = await _idle(app_client, dev, 16)
    again = await _report_gap(app_client, dev, 0, payload=d["_payload"])
    assert (again["reason"], again["lock_event_id"]) == ("duplicate", d["lock_event_id"])
    await _approve(app_client, owner, dev, d["lock_event_id"])
    late = await _report_gap(app_client, dev, 0, payload=d["_payload"])
    assert (late["action"], late["lock_event_id"]) == ("none", d["lock_event_id"])
    assert (await _state(app_client, dev))["state"] == "OFF_DUTY"
    assert [le.id for le in (await db.scalars(select(LockEvent))).all()] == [d["lock_event_id"]]


async def test_an_absurd_start_time_saves_only_the_working_minutes(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)  # checked in 2 h ago
    _always(monkeypatch)
    payload = {"closed_at": "1970-01-01T00:00:00Z", "reopened_at": now().isoformat(), "kind": "idle"}
    d = await _report_gap(app_client, dev, 0, payload=payload)
    assert d["action"] == "lock"
    assert 100 < await _gap_min(db, d) < 130


async def test_for_one_employee_only(app_client, config_path):
    text = config_path.read_text(encoding="utf-8")
    text = text.replace("  employees: {}", "  employees:\n    EMP-1:\n      lock:\n        idle_lock_always: true")
    config_path.write_text(text, encoding="utf-8")
    get_runtime_config().load()
    owner, dev, _ = await _setup(app_client)
    dev2, _ = await enroll(app_client, owner, "EMP-2", "LAPTOP-2")
    await crm_event(app_client, "EMP-1", "punch_out", ago(60))
    assert (await _idle(app_client, dev, 20))["action"] == "lock"
    assert (await _idle(app_client, dev2, 20))["action"] == "none"  # never checked in


@pytest.mark.parametrize("bad", ['"²"', '"٣"', "[]", "1e300", "-1", '"|"', "null", '""', "1", '"true"', '"yes"'])
async def test_odd_values_are_refused_and_the_old_config_stays(app_client, config_path, bad):
    good = config_path.read_text(encoding="utf-8")
    assert "idle_lock_always: false" in good
    config_path.write_text(good.replace("idle_lock_always: false", f"idle_lock_always: {bad}"), encoding="utf-8")
    before = get_runtime_config().config
    try:
        get_runtime_config().load()
    except ConfigError:
        pass
    assert get_runtime_config().config.lock.idle_lock_always is False
    assert get_runtime_config().config == before


@pytest.mark.parametrize(
    "change",
    [
        {},
        {"event": None},
        {"event": {}},
        {"event": "x" * 31},
        {"event": ""},
        {"break_type": {}},
        {"break_type": "x" * 300},
        {"break_type": "a\ud800"},
        {"break_type": "a\x00b"},
        {"id": "x" * 101},
        {"id": None},
        {"id": "a\x00"},
        {"employee_id": "x" * 65},
        {"at": "0001-01-01T00:00:00+05:30"},
        {"at": None},
    ],
)
async def test_an_odd_crm_change_never_stops_the_lock(app_client, monkeypatch, change):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    good = {"id": "x1", "employee_id": "EMP-1", "event": "leave", "at": ago(1).isoformat(), "break_type": None}
    answer = {"changes": [{**good, **change}]}
    client = CrmApiClient(
        "http://crm", "k", transport=httpx.MockTransport(lambda r: httpx.Response(200, text=json.dumps(answer)))
    )
    if change:  # Postgres refuses these; SQLite does not, so check that they never get that far
        with pytest.raises(CrmError):
            await client.attendance_for("EMP-1", ago(60), now())
    set_crm_client(client)
    assert (await _idle(app_client, dev, 16))["reason"] == "locked"


@pytest.mark.parametrize(
    "answer",
    [
        [],
        "x",
        None,
        {"changes": [{}]},
        {"changes": ["x"]},
        {"changes": None},
        {"changes": [{"id": 1, "employee_id": 1, "event": "punch_in", "at": 5}]},
    ],
)
async def test_a_wrong_crm_answer_never_stops_the_lock(app_client, monkeypatch, answer):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    broken = CrmApiClient("http://crm", "k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answer)))
    set_crm_client(broken)
    assert (await _idle(app_client, dev, 16))["reason"] == "locked"


async def test_approvers_see_the_whole_idle_time(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", ago(30), "lunch")
    d = await _idle(app_client, dev, 16)
    await app_client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": d["lock_event_id"], "reason_code": "other"}
    )
    alert = await db.scalar(select(Alert).where(Alert.type == "lock.requested"))
    assert (alert.data["gap_min"], round(alert.data["total_min"])) == (0, 16)
    log = await db.scalar(select(AuditLog).where(AuditLog.action == "device_locked"))
    assert (log.data["gap_min"], round(log.data["total_min"])) == (0, 16)


async def test_deeply_nested_crm_json_never_stops_the_lock(app_client, monkeypatch):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    text = '{"changes":' + "[" * 100_000 + "]" * 100_000 + "}"
    set_crm_client(CrmApiClient("http://crm", "k", transport=httpx.MockTransport(lambda r: httpx.Response(200, text=text))))
    assert (await _idle(app_client, dev, 16))["reason"] == "locked"


async def test_one_odd_event_in_the_feed_never_stops_everyone_else():
    good = {"id": "g1", "employee_id": "EMP-1", "event": "punch_in", "at": ago(1).isoformat()}
    odd = [{**good, "employee_id": None}, {**good, "id": "x" * 101}, {**good, "at": "never"}, "x", {}]
    answer = {"changes": [*odd, good], "server_time": "2026-12-01T10:00:00Z"}
    client = CrmApiClient("http://crm", "k", transport=httpx.MockTransport(lambda r: httpx.Response(200, json=answer)))
    batch = await client.attendance_changes(None)
    assert [c.id for c in batch.changes] == ["g1"]
    assert batch.cursor == "2026-12-01T10:00:00Z"
