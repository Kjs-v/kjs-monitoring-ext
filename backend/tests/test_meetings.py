"""Meetings: a CRM break of a meeting type. Not tracked, never locked, counted as productive working time."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.runtime_config import get_runtime_config
from app.models import Employee, LockEvent
from app.services.reports import build_daily_summary
from tests.conftest import ago, crm_event, now
from tests.test_idle_lock_always import _always
from tests.test_lock import _idle, _report_gap, _setup, _state


def _today():
    return now().astimezone(get_runtime_config().config.tz).date()


@pytest.fixture
def not_near_midnight():
    # The summaries below are for today: a meeting 2 hours ago must be on the same local day.
    if (now().astimezone(get_runtime_config().config.tz) - timedelta(hours=3)).date() != _today():
        pytest.skip("too close to midnight for a same-day summary")


async def test_a_meeting_is_its_own_state_and_ends_back_at_work(app_client):
    _, dev, _ = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", break_type="meeting")
    assert (await _state(app_client, dev))["state"] == "MEETING"
    await crm_event(app_client, "EMP-1", "break_end")
    assert (await _state(app_client, dev))["state"] == "WORKING"
    await crm_event(app_client, "EMP-1", "break_start", break_type="tea")
    assert (await _state(app_client, dev))["state"] == "BREAK"


async def test_a_meeting_pauses_even_when_breaks_do_not(app_client, monkeypatch):
    monkeypatch.setattr(get_runtime_config().config.attendance, "pause_break_types", ["lunch"])
    get_runtime_config()._effective_cache.clear()
    _, dev, _ = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", break_type="tea")
    assert (await _state(app_client, dev))["state"] == "WORKING"
    await crm_event(app_client, "EMP-1", "break_end")
    await crm_event(app_client, "EMP-1", "break_start", break_type="meeting")
    assert (await _state(app_client, dev))["state"] == "MEETING"


async def test_a_closed_laptop_in_a_meeting_never_locks(app_client, db):
    _, dev, _ = await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", ago(50), break_type="meeting")
    d = await _report_gap(app_client, dev, 45)  # shut for the whole meeting
    assert d["action"] == "none"
    assert (await _state(app_client, dev))["state"] == "MEETING"


async def test_nothing_locks_in_a_meeting_even_with_idle_lock_always(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _always(monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", break_type="meeting")
    d = await _idle(app_client, dev, 30)
    assert d["action"] == "none" and d["reason"] == "not_working_now"
    assert (await _state(app_client, dev))["state"] == "MEETING"
    # On a normal break idle_lock_always still locks
    await crm_event(app_client, "EMP-1", "break_end")
    await crm_event(app_client, "EMP-1", "break_start", break_type="tea")
    assert (await _idle(app_client, dev, 30))["action"] == "lock"


async def test_meeting_time_counts_as_worked_and_productive(app_client, db, not_near_midnight):
    await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", ago(90), break_type="meeting")
    await crm_event(app_client, "EMP-1", "break_end", ago(30))
    await crm_event(app_client, "EMP-1", "break_start", ago(20), break_type="tea")
    await crm_event(app_client, "EMP-1", "break_end", ago(10))
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    row = await build_daily_summary(db, emp, _today())
    assert row.meeting_min == 60
    assert 109 <= row.worked_min <= 111  # 120 punched in, minus the 10-minute tea break
    assert row.productive_min == 60 and float(row.productive_pct) == 100.0


async def test_an_open_meeting_counts_up_to_now(app_client, db, not_near_midnight):
    await _setup(app_client)
    await crm_event(app_client, "EMP-1", "break_start", ago(25), break_type="meeting")
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    assert 24 <= (await build_daily_summary(db, emp, _today())).meeting_min <= 26


async def _unlock(client, owner, dev, lock_event_id, reason):
    r = await client.post(
        "/api/agent/unlock-requests", headers=dev, json={"lock_event_id": lock_event_id, "reason_code": reason}
    )
    assert r.status_code == 200, r.text
    rid = r.json()["unlock_request_id"]
    r = await client.post(f"/api/admin/unlock-requests/{rid}/decision", headers=owner, json={"decision": "approved"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize(("reason", "as_meeting"), [("meeting", True), ("client_visit", True), ("power_cut", False)])
async def test_a_lock_approved_as_a_meeting_counts_as_a_meeting(app_client, db, reason, as_meeting, not_near_midnight):
    owner, dev, _ = await _setup(app_client)
    d = await _report_gap(app_client, dev, 40, 10)
    assert d["action"] == "lock"
    await _unlock(app_client, owner, dev, d["lock_event_id"], reason)
    gap = round(float((await db.get(LockEvent, d["lock_event_id"])).working_gap_min))
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    row = await build_daily_summary(db, emp, _today())
    if as_meeting:
        assert (row.meeting_min, row.unaccounted_min, row.productive_min) == (gap, 0, gap)
    else:
        assert (row.meeting_min, row.unaccounted_min, row.productive_min) == (0, gap, 0)
