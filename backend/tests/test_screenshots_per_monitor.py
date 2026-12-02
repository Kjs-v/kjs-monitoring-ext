"""tracking.screenshot_per_monitor: one picture per monitor, the same moment."""

import io
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import select

from app.core.runtime_config import RetentionConfig, get_runtime_config
from app.models import Screenshot
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


def _jpeg(width=2560, height=1440) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (width, height), "navy").save(out, "JPEG")
    return out.getvalue()


async def _setup(client):
    await seed_people(client)
    owner = await make_admin(client)
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(60))
    return owner, dev, reg


async def _shot(client, dev, at, want=200, **form):
    r = await client.post(
        "/api/agent/screenshots",
        headers=dev,
        data={"taken_at": at.isoformat(), "monitor_count": "2", **form},
        files={"file": ("s.jpg", _jpeg(), "image/jpeg")},
    )
    assert r.status_code == want, r.text
    return r.json()


def _day(minutes=5):
    return ago(minutes).astimezone(get_runtime_config().config.tz).date().isoformat()


async def test_off_unless_configured_and_15_days(app_client):
    _, _, reg = await _setup(app_client)
    assert reg["config"]["tracking"]["screenshot_per_monitor"] is False
    assert get_runtime_config().config.retention.screenshots_days == 15
    assert RetentionConfig().screenshots_days == 15  # also when the file does not say


async def test_one_moment_on_two_monitors_is_two_readable_pictures_but_one_in_reports(app_client):
    owner, dev, _ = await _setup(app_client)
    first, second = ago(6), ago(5)
    for at, monitor in ((second, "2"), (first, "2"), (first, "1"), (second, "1")):
        assert (await _shot(app_client, dev, at, monitor=monitor))["stored"]
    params = {"employee_id": "EMP-1", "date": _day()}
    shots = (await app_client.get("/api/admin/screenshots", headers=owner, params=params)).json()["screenshots"]
    assert [(s["monitor"], s["monitor_count"]) for s in shots] == [(1, 2), (2, 2), (1, 2), (2, 2)]
    img = Image.open(io.BytesIO((await app_client.get(shots[1]["full_url"])).content))
    assert img.width == 1920  # each monitor has the full width, not half of it
    r = await app_client.get("/api/admin/reports/daily", headers=owner, params=params)
    assert r.json()["screenshot_count"] == 2


async def test_an_older_agent_still_sends_all_monitors_in_one(app_client, db):
    owner, dev, _ = await _setup(app_client)
    await _shot(app_client, dev, ago(5))
    assert (await db.scalar(select(Screenshot))).monitor is None
    params = {"employee_id": "EMP-1", "date": _day()}
    assert (await app_client.get("/api/admin/screenshots", headers=owner, params=params)).json()["screenshots"][0][
        "monitor"
    ] is None


async def test_the_crm_gets_the_monitor_too(app_client):
    _, dev, _ = await _setup(app_client)
    await make_admin(app_client, role="hr", email="hr@test.local", crm_employee_id="HR-1")
    await _shot(app_client, dev, ago(5), monitor="2")
    r = await app_client.get(
        "/api/crm/screenshots", headers={**CRM_HEADERS, "X-Actor": "HR-1"}, params={"employee_id": "EMP-1", "date": _day()}
    )
    assert [s["monitor"] for s in r.json()["screenshots"]] == [2]


@pytest.mark.parametrize("bad", ["0", "17", "-1", "²", "1e300", "a", "1.5", "|"])
async def test_odd_monitor_numbers_are_refused(app_client, db, bad):
    _, dev, _ = await _setup(app_client)
    await _shot(app_client, dev, ago(5), want=422, monitor=bad)
    assert await db.scalar(select(Screenshot)) is None


async def test_limits_16_and_1(app_client):
    _, dev, _ = await _setup(app_client)
    for n in ("1", "16"):
        assert (await _shot(app_client, dev, ago(5), monitor=n))["stored"]


async def test_old_pictures_go_after_screenshots_days_with_their_files(app_client, db, tmp_path):
    from pathlib import Path

    from app.core.settings import get_settings
    from app.jobs import job_purge

    _, dev, _ = await _setup(app_client)
    for m in ("1", "2"):
        await _shot(app_client, dev, ago(5), monitor=m)
    old, new = (await db.scalars(select(Screenshot).order_by(Screenshot.monitor))).all()
    old.taken_at, new.taken_at = now() - timedelta(days=15, minutes=5), now() - timedelta(days=14, hours=23)
    gone, kept, kept_id = old.storage_path, new.storage_path, new.id
    await db.commit()
    await job_purge()
    db.expire_all()
    assert [s.id for s in (await db.scalars(select(Screenshot))).all()] == [kept_id]
    base = Path(get_settings().screenshot_dir)
    assert not (base / gone).exists() and (base / kept).exists()


@pytest.mark.parametrize("bad", ['"yes"', "1", "null", '"²"', "[]"])
async def test_odd_settings_are_refused_and_the_old_config_stays(app_client, config_path, bad):
    good = config_path.read_text(encoding="utf-8")
    assert "screenshot_per_monitor: false" in good
    before = get_runtime_config().config
    config_path.write_text(good.replace("screenshot_per_monitor: false", f"screenshot_per_monitor: {bad}"), encoding="utf-8")
    try:
        get_runtime_config().load()
    except Exception:  # noqa: BLE001  (refused either way; what counts is the config in use)
        pass
    assert get_runtime_config().config == before


async def test_a_day_whose_pictures_are_deleted_keeps_its_saved_number(app_client, db):
    from app.models import DailySummary, Employee
    from app.services.reports import build_daily_summary

    _, dev, _ = await _setup(app_client)
    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    tz = get_runtime_config().config.tz
    old, recent = (now().astimezone(tz).date() - timedelta(days=d) for d in (20, 3))
    for day in (old, recent):
        row = await build_daily_summary(db, emp, day)
        row.screenshot_count = 48
    await db.commit()
    assert (await build_daily_summary(db, emp, old)).screenshot_count == 48
    assert (await build_daily_summary(db, emp, recent)).screenshot_count == 48
    assert await db.get(DailySummary, (emp.id, old.isoformat()))


async def test_a_picture_sent_twice_is_stored_once(app_client, db):
    _, dev, _ = await _setup(app_client)
    at = ago(5)
    first = await _shot(app_client, dev, at, monitor="2")
    again = await _shot(app_client, dev, at, monitor="2")
    assert again == first
    await _shot(app_client, dev, at, monitor="1")
    await _shot(app_client, dev, at)
    await _shot(app_client, dev, at)
    rows = (await db.scalars(select(Screenshot))).all()
    assert sorted(str(r.monitor) for r in rows) == ["1", "2", "None"]


async def test_never_screen_3_of_1(app_client, db):
    _, dev, _ = await _setup(app_client)
    await _shot(app_client, dev, ago(5), monitor="3", monitor_count="1")
    assert (await db.scalar(select(Screenshot))).monitor_count == 3


async def _summary(db, day, keep=48):
    from app.models import Employee
    from app.services.reports import build_daily_summary

    emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == "EMP-1"))
    (await build_daily_summary(db, emp, day)).screenshot_count = keep
    await db.commit()
    return (await build_daily_summary(db, emp, day)).screenshot_count


async def test_a_longer_retention_set_later_never_loses_a_saved_number(app_client, db, monkeypatch):
    await _setup(app_client)
    monkeypatch.setattr(get_runtime_config().config.retention, "screenshots_days", 30)  # the pictures went at 15
    get_runtime_config()._effective_cache.clear()
    day = now().astimezone(get_runtime_config().config.tz).date() - timedelta(days=20)
    assert await _summary(db, day) == 48


async def test_a_retention_for_one_department_never_loses_a_saved_number(app_client, db, config_path):
    text = config_path.read_text(encoding="utf-8")
    text = text.replace(
        "  departments: {}", "  departments:\n    Engineering:\n      retention:\n        screenshots_days: 60", 1
    )
    config_path.write_text(text, encoding="utf-8")
    get_runtime_config().load()
    assert get_runtime_config().effective("Engineering", "EMP-1").retention.screenshots_days == 60
    await _setup(app_client)
    day = now().astimezone(get_runtime_config().config.tz).date() - timedelta(days=20)
    assert await _summary(db, day) == 48


async def test_the_same_picture_again_while_the_first_is_processed_is_stored_once(app_client, db, monkeypatch):
    """Really at once only Postgres can decide (SQLite has no row locks); here the second one comes in between."""
    from app.core import db as dbmod
    from app.models import Device
    from app.services import screenshots

    _, dev, reg = await _setup(app_client)
    at, before, real, seen = ago(5), _files(), screenshots.asyncio.to_thread, []

    async def meanwhile(*a):
        size = await real(*a)
        seen.append(1)
        if len(seen) == 1:  # the first picture is processed, not stored yet
            async with dbmod.session_factory()() as other:
                await screenshots.store_screenshot(other, await other.get(Device, reg["device_id"]), at, 2, _jpeg(), 1)
        return size

    monkeypatch.setattr(screenshots.asyncio, "to_thread", meanwhile)
    await _shot(app_client, dev, at, monitor="1")
    assert len(seen) == 2
    rows = (await db.scalars(select(Screenshot))).all()
    assert len(rows) == 1
    assert _files() - before == {rows[0].storage_path, rows[0].thumb_path}  # nothing left over


def _files() -> set[str]:
    from pathlib import Path

    from app.core.settings import get_settings

    base = Path(get_settings().screenshot_dir)
    return {f.relative_to(base).as_posix() for f in base.rglob("*.enc")}


async def test_a_break_recorded_while_the_picture_is_processed_wins(app_client, db, monkeypatch):
    from app.services import screenshots

    _, dev, _ = await _setup(app_client)
    real = screenshots._process_and_write
    loop_calls = []

    def slow(*a):
        size = real(*a)
        loop_calls.append(a)
        return size

    monkeypatch.setattr(screenshots, "_process_and_write", slow)
    seen = []
    original = screenshots.working_intervals

    async def changing(*a):
        seen.append(1)
        return await original(*a) if len(seen) == 1 else []  # a break is known by the second look

    monkeypatch.setattr(screenshots, "working_intervals", changing)
    r = await _shot(app_client, dev, ago(5), monitor="1")
    assert r["stored"] is False and loop_calls
    assert await db.scalar(select(Screenshot)) is None
