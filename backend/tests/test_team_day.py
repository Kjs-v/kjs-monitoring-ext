"""GET /api/crm/team-day: everyone's day in one call, for the CRM's Employee Monitoring page."""

from datetime import timedelta

from sqlalchemy import select

from app.core import db as dbmod
from app.core.runtime_config import get_runtime_config
from app.models import DailySummary, Employee
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


def _today():
    return now().astimezone(get_runtime_config().config.tz).date()


async def _get(client, day=None):
    r = await client.get("/api/crm/team-day", headers=CRM_HEADERS, params={"date": (day or _today()).isoformat()})
    assert r.status_code == 200, r.text
    return {p["employee_id"]: p for p in r.json()["people"]}


async def _spans(client, dev, *spans):
    r = await client.post("/api/agent/events", headers=dev, json={"events": [
        {"source": s, "started_at": ago(a).isoformat(), "ended_at": ago(b).isoformat(),
         "app_name": app, "domain": dom, "is_idle": idle}
        for s, a, b, app, dom, idle in spans]})
    assert r.status_code == 200, r.text


async def _setup(client):
    await seed_people(client)
    dev, _ = await enroll(client, await make_admin(client))
    await crm_event(client, "EMP-1", "punch_in", ago(30))
    return dev


async def test_needs_the_key(app_client):
    assert (await app_client.get("/api/crm/team-day", params={"date": "2026-12-01"})).status_code == 401


async def test_everyone_is_listed_with_their_day(app_client):
    dev = await _setup(app_client)
    await _spans(app_client, dev, ("app", 20, 10, "excel.exe", None, False), ("app", 10, 6, "excel.exe", None, True))
    people = await _get(app_client)
    me = people["EMP-1"]
    assert me["status"] == "WORKING" and me["devices"][0]["hostname"]
    assert me["day"]["active_min"] == 10 and me["day"]["idle_min"] == 4 and 25 <= me["day"]["worked_min"] <= 31
    assert people["EMP-2"]["status"] == "NO_DEVICE" and people["EMP-2"]["day"] is None  # nothing recorded


async def test_what_they_use_right_now(app_client):
    dev = await _setup(app_client)
    # The site was sampled a little before the browser itself: still the site
    await _spans(app_client, dev, ("app", 8, 4, "excel.exe", None, False), ("app", 3, 1, "chrome.exe", None, False),
                 ("web", 3, 1.5, "chrome.exe", "example.com", False))
    assert (await _get(app_client))["EMP-1"]["using"] == "example.com"
    await crm_event(app_client, "EMP-1", "punch_out", ago(0))
    assert (await _get(app_client))["EMP-1"]["using"] is None  # not working: nothing is shown


async def test_old_activity_is_not_now(app_client):
    dev = await _setup(app_client)
    await _spans(app_client, dev, ("app", 25, 20, "excel.exe", None, False))
    assert (await _get(app_client))["EMP-1"]["using"] is None


async def test_a_past_day_is_read_as_saved_and_never_rebuilt(app_client):
    await _setup(app_client)
    day = _today() - timedelta(days=3)
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        db.add(DailySummary(employee_id=emp.id, date=day.isoformat(), worked_min=480, active_min=400, updated_at=ago(5000)))
        await db.commit()
    people = await _get(app_client, day)
    assert people["EMP-1"]["day"]["worked_min"] == 480 and people["EMP-1"]["using"] is None
    assert people["EMP-2"]["day"] is None
    async with dbmod.session_factory()() as db:
        row = await db.scalar(select(DailySummary).where(DailySummary.date == day.isoformat()))
        assert row.worked_min == 480


async def test_people_who_left_are_not_listed(app_client):
    await _setup(app_client)
    async with dbmod.session_factory()() as db:
        (await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-3"))).status = "exited"
        await db.commit()
    assert "EMP-3" not in await _get(app_client)


async def test_todays_numbers_are_built_at_most_every_two_minutes(app_client):
    dev = await _setup(app_client)
    await _spans(app_client, dev, ("app", 20, 15, "excel.exe", None, False))
    assert (await _get(app_client))["EMP-1"]["day"]["active_min"] == 5
    await _spans(app_client, dev, ("app", 14, 9, "excel.exe", None, False))
    assert (await _get(app_client))["EMP-1"]["day"]["active_min"] == 5  # still fresh enough
    async with dbmod.session_factory()() as db:
        (await db.scalar(select(DailySummary))).updated_at = ago(3)
        await db.commit()
    assert (await _get(app_client))["EMP-1"]["day"]["active_min"] == 10


async def test_an_app_beats_a_site_left_open_behind_it(app_client):
    dev = await _setup(app_client)
    await _spans(app_client, dev, ("app", 4, 1, "excel.exe", None, False), ("web", 4, 0.5, "chrome.exe", "example.com", False))
    assert (await _get(app_client))["EMP-1"]["using"] == "excel.exe"


async def test_idle_now_shows_nothing(app_client):
    dev = await _setup(app_client)
    await _spans(app_client, dev, ("app", 8, 3, "excel.exe", None, False), ("app", 3, 1, "excel.exe", None, True))
    assert (await _get(app_client))["EMP-1"]["using"] is None


async def test_yesterday_is_built_again_when_it_is_old(app_client):
    """A laptop that was offline uploads late."""
    await _setup(app_client)
    day = _today() - timedelta(days=1)
    async with dbmod.session_factory()() as db:
        emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
        db.add(DailySummary(employee_id=emp.id, date=day.isoformat(), worked_min=999, updated_at=ago(60)))
        await db.commit()
    assert (await _get(app_client, day))["EMP-1"]["day"]["worked_min"] < 999


async def test_off_duty_people_are_not_rebuilt_on_every_look(app_client):
    await _setup(app_client)
    await _get(app_client)
    await crm_event(app_client, "EMP-1", "punch_out", ago(0))
    async with dbmod.session_factory()() as db:
        row = await db.scalar(select(DailySummary))
        row.worked_min, row.updated_at = 777, ago(10)
        await db.commit()
    assert (await _get(app_client))["EMP-1"]["day"]["worked_min"] == 777
