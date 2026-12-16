"""lock.idle_daily_limit_min: idle time added up over the day locks the laptop, then again every idle_daily_step_min."""

from sqlalchemy import select, update

from app.core.runtime_config import get_runtime_config
from app.models import AuditLog, LockEvent
from tests.conftest import ago, crm_event
from tests.test_idle_lock_always import _approve
from tests.test_lock import _idle, _setup, _state


def _daily(monkeypatch, limit=10, step=5):
    lock = get_runtime_config().config.lock
    monkeypatch.setattr(lock, "idle_daily_limit_min", limit)
    monkeypatch.setattr(lock, "idle_daily_step_min", step)
    get_runtime_config()._effective_cache.clear()


async def _idle_span(client, dev, a, b):
    """No mouse or keyboard from `a` to `b` minutes ago."""
    r = await client.post(
        "/api/agent/events",
        headers=dev,
        json={
            "events": [
                {
                    "source": "app",
                    "started_at": ago(a).isoformat(),
                    "ended_at": ago(b).isoformat(),
                    "app_name": "excel.exe",
                    "is_idle": True,
                }
            ]
        },
    )
    assert r.status_code == 200, r.text


async def _daily_locks(db) -> list[LockEvent]:
    return list((await db.scalars(select(LockEvent).where(LockEvent.kind == "idle_daily").order_by(LockEvent.id))).all())


async def _unlocked_at(db, lock_id, minutes_ago):
    """As if the admin had approved this lock minutes ago."""
    await db.execute(update(LockEvent).where(LockEvent.id == lock_id).values(unlocked_at=ago(minutes_ago)))
    await db.commit()


async def test_idle_added_up_over_the_day_locks(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _daily(monkeypatch)
    await _idle_span(app_client, dev, 60, 55)  # 5 min
    assert (await _state(app_client, dev))["state"] == "WORKING"
    await _idle_span(app_client, dev, 50, 44)  # 6 more: 11 > 10
    s = await _state(app_client, dev)
    assert s["state"] == "LOCKED"
    assert s["lock_message"] == "Your idle time today is over 10 minutes. Ask your admin to approve the unlock."
    [le] = await _daily_locks(db)
    assert (le.status, float(le.working_gap_min), le.id) == ("locked", 11.0, s["lock_event_id"])
    assert await db.scalar(select(AuditLog).where(AuditLog.action == "device_locked"))


async def test_locks_again_after_every_step_more_idle_minutes(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client)
    _daily(monkeypatch)
    await _idle_span(app_client, dev, 60, 49)  # 11 min: locked
    [first] = await _daily_locks(db)
    await _approve(app_client, owner, dev, first.id)
    assert (await _state(app_client, dev))["state"] == "WORKING"
    await _unlocked_at(db, first.id, 40)
    await _idle_span(app_client, dev, 30, 27)  # 3 min since the unlock: not yet
    assert (await _state(app_client, dev))["state"] == "WORKING"
    await _idle_span(app_client, dev, 20, 17)  # 6 min since the unlock: locked again
    assert (await _state(app_client, dev))["state"] == "LOCKED"
    assert [float(x.working_gap_min) for x in await _daily_locks(db)] == [11.0, 17.0]


async def test_a_15_minute_idle_lock_at_the_same_time_is_not_counted_twice(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client)
    _daily(monkeypatch)
    d = await _idle(app_client, dev, 16)  # the one-stretch rule locks first
    assert d["action"] == "lock"
    await _approve(app_client, owner, dev, d["lock_event_id"])
    await _unlocked_at(db, d["lock_event_id"], 40)
    await _idle_span(app_client, dev, 60, 48)  # the same idle minutes arrive: 12 > 10, but all before the unlock
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert await _daily_locks(db) == []


async def test_breaks_and_short_days_do_not_count(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _daily(monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", ago(70), "lunch")
    await _idle_span(app_client, dev, 60, 40)  # 20 min, all on the break: never stored
    await crm_event(app_client, "EMP-1", "break_end", ago(35), "lunch")
    await _idle_span(app_client, dev, 30, 25)  # 5 min of working time
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert await _daily_locks(db) == []


async def test_off_when_zero(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _daily(monkeypatch, limit=0)
    await _idle_span(app_client, dev, 60, 30)
    assert (await _state(app_client, dev))["state"] == "WORKING"
    assert (await _state(app_client, dev))["lock_message"] is None


async def test_the_one_stretch_rule_still_works_on_its_own(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client)
    _daily(monkeypatch, limit=600)
    d = await _idle(app_client, dev, 16)
    assert (d["action"], d["reason"]) == ("lock", "locked")
    le = await db.get(LockEvent, d["lock_event_id"])
    assert le.kind == "idle"
    assert (await _state(app_client, dev))["lock_message"] is None  # the laptop's own idle text


async def test_the_lock_holds_when_the_push_to_the_laptop_fails(app_client, monkeypatch, db):
    from app.services import lock_engine

    async def down(*a, **k):
        raise ConnectionError("redis down")

    _, dev, _ = await _setup(app_client)
    _daily(monkeypatch)
    monkeypatch.setattr(lock_engine.hub, "send", down)
    await _idle_span(app_client, dev, 60, 49)  # 11 min: the upload still succeeds
    s = await _state(app_client, dev)
    assert s["state"] == "LOCKED" and s["lock_message"].startswith("Your idle time today")
    assert len(await _daily_locks(db)) == 1
