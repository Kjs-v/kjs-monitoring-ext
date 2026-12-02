"""tracking.open_items_enabled: everything that is open (windows, tabs, programs), not only what is in front."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.runtime_config import get_runtime_config
from app.models import ActivityEvent, Alert, AuditLog, OpenItem
from tests.conftest import CRM_HEADERS, ago, crm_event, enroll, make_admin, now, seed_people


def _config(monkeypatch, **values):
    for name, value in {"open_items_enabled": True, "background_programs": True, **values}.items():
        monkeypatch.setattr(get_runtime_config().config.tracking, name, value)
    get_runtime_config()._effective_cache.clear()


async def _setup(client, monkeypatch, punch_in_minutes_ago=120, **values):
    _config(monkeypatch, **values)
    await seed_people(client)
    owner = await make_admin(client)
    dev, reg = await enroll(client, owner)
    await crm_event(client, "EMP-1", "punch_in", ago(punch_in_minutes_ago))
    return owner, dev, reg


def _tab(start=30, end=10, **kw):
    return {
        "kind": "tab", "item": "7", "app_name": "chrome.exe", "title": "Song", "domain": "youtube.com",
        "started_at": ago(start).isoformat(), "ended_at": ago(end).isoformat(), **kw,
    }  # fmt: skip


async def _send(client, dev, *items, want=200):
    r = await client.post("/api/agent/open-items", headers=dev, json={"items": list(items)})
    assert r.status_code == want, r.text
    return r.json()


async def _rows(db):
    return (
        await db.scalars(select(OpenItem).order_by(OpenItem.started_at, OpenItem.id).execution_options(populate_existing=True))
    ).all()


async def _day(client, headers, **params):
    day = ago(11).astimezone(get_runtime_config().config.tz).date().isoformat()
    return await client.get("/api/admin/open-items", headers=headers, params={"employee_id": "EMP-1", "date": day, **params})


async def test_off_unless_configured(app_client, db):
    await seed_people(app_client)
    owner = await make_admin(app_client)
    dev, reg = await enroll(app_client, owner)
    t = reg["config"]["tracking"]
    assert (t["open_items_enabled"], t["background_programs"]) == (False, False)
    await crm_event(app_client, "EMP-1", "punch_in", ago(60))
    assert (await _send(app_client, dev, _tab()))["stored"] == 0
    assert await _rows(db) == []


async def test_an_open_item_grows_and_a_retry_or_late_part_never_shrinks_or_doubles_it(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    start = ago(30).isoformat()
    for end, sound in ((20, 60), (10, 300), (10, 300), (20, 60)):
        await _send(app_client, dev, {**_tab(end=end, sound_sec=sound), "started_at": start})
    (row,) = await _rows(db)
    assert abs((row.ended_at - ago(10)).total_seconds()) < 60
    assert (row.kind, row.domain, row.title, row.sound_sec) == ("tab", "youtube.com", "Song", 300)


async def test_the_same_page_in_two_tabs_is_two_items(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    a = _tab()
    await _send(app_client, dev, a, {**a, "item": "8"})
    assert len(await _rows(db)) == 2


async def test_only_working_time_is_kept_also_when_the_break_is_known_only_later(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch, punch_in_minutes_ago=60)
    item = _tab(start=90, end=5)
    await _send(app_client, dev, item)
    (row,) = await _rows(db)
    assert abs((row.started_at - ago(60)).total_seconds()) < 60  # before the check-in: never stored
    await crm_event(app_client, "EMP-1", "break_start", ago(40), "lunch")
    (row,) = await _rows(db)
    assert abs((row.ended_at - ago(40)).total_seconds()) < 60  # cut back to the real break start
    await crm_event(app_client, "EMP-1", "break_end", ago(20))
    await _send(app_client, dev, item)
    first, second = await _rows(db)
    assert abs((first.ended_at - ago(40)).total_seconds()) < 60
    assert abs((second.started_at - ago(20)).total_seconds()) < 60


async def test_a_late_reported_break_also_cuts_the_start_and_deletes_what_lies_inside(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(item="start", start=35, end=5), _tab(item="inside", start=35, end=25))
    app_client.fake_crm.add("EMP-1", "break_start", ago(40), "lunch")
    app_client.fake_crm.add("EMP-1", "break_end", ago(20))
    from app.services.crm_client import get_crm_client
    from app.services.crm_sync import poll_attendance

    await poll_attendance(db, get_crm_client())
    (row,) = await _rows(db)
    assert abs((row.started_at - ago(20)).total_seconds()) < 60 and abs((row.ended_at - ago(5)).total_seconds()) < 60
    # sent again afterwards: the same row, not a second one
    await _send(app_client, dev, _tab(item="start", start=35, end=3))
    assert len(await _rows(db)) == 1


async def test_a_late_break_keeps_the_working_time_after_it_of_something_already_closed(app_client, monkeypatch, db):
    from app.services.crm_client import get_crm_client
    from app.services.crm_sync import poll_attendance

    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(start=70, end=10, sound_sec=600))
    for event, at in (("break_start", 50), ("break_end", 40), ("break_start", 30), ("break_end", 25)):
        app_client.fake_crm.add("EMP-1", event, ago(at), "tea" if event == "break_start" else None)
    await poll_attendance(db, get_crm_client())
    rows = await _rows(db)
    got = [(round((now() - r.started_at).total_seconds() / 60), round((now() - r.ended_at).total_seconds() / 60)) for r in rows]
    assert got == [(70, 50), (40, 30), (25, 10)]
    assert all(r.title == "Song" for r in rows)
    assert 300 < sum(r.sound_sec for r in rows) <= 600  # shared out, never counted twice


async def test_sound_is_shared_between_working_periods_and_days(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client, monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", ago(40), "tea")
    await crm_event(app_client, "EMP-1", "break_end", ago(30))
    await _send(app_client, dev, _tab(start=60, end=10, sound_sec=600))
    rows = await _rows(db)
    assert len(rows) == 2 and sum(r.sound_sec for r in rows) <= 600
    from app.services.open_items import day_items

    (row, other) = rows
    await db.delete(other)
    row.started_at, row.ended_at, row.sound_sec = ago(60), ago(40), 1200
    await db.commit()
    (half,) = (await day_items(db, [row.device_id], ago(50), now(), None, None, False))["items"]
    assert 590 <= half["sound_sec"] <= 610


async def test_nothing_is_kept_on_a_break_or_off_duty(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await crm_event(app_client, "EMP-1", "break_start", ago(40), "lunch")
    assert (await _send(app_client, dev, _tab(start=30, end=5)))["stored"] == 0
    assert await _rows(db) == []


async def test_links_lose_query_and_need_record_links(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(url="https://u:p@a.com/x?token=s#f"))
    _config(monkeypatch, record_links=True)
    await _send(app_client, dev, _tab(item="9", url="https://u:p@a.com/x?token=s#f"), _tab(item="10", url="javascript:alert(1)"))
    assert [r.url for r in sorted(await _rows(db), key=lambda r: r.id)] == [None, "https://a.com/x", None]


async def test_programs_need_their_own_switch(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch, background_programs=False)
    prog = {**_tab(), "kind": "program", "item": "x.exe", "app_name": "x.exe", "domain": None, "title": None}
    await _send(app_client, dev, prog)
    assert await _rows(db) == []
    _config(monkeypatch)
    await _send(app_client, dev, prog)
    assert [r.app_name for r in await _rows(db)] == ["x.exe"]


@pytest.mark.parametrize("text", ["", "   ", "🙂" * 900, "a\nb\tc", "a|b%c'\"", "\x00nul", "\ud83d half", "²٣", "x" * 9000])
async def test_odd_titles_are_kept_safely_and_never_refused(app_client, monkeypatch, db, text):
    _, dev, _ = await _setup(app_client, monkeypatch)
    import json

    body = json.dumps({"items": [_tab(title=text, app_name=text, item=text[:50])]})  # \ud83d alone is valid JSON text
    r = await app_client.post("/api/agent/open-items", headers={**dev, "content-type": "application/json"}, content=body)
    assert r.status_code == 200, r.text
    (row,) = await _rows(db)
    assert len(row.title or "") <= 500 and len(row.app_name or "") <= 200
    (row.title or "").encode("utf-8")  # what Postgres does
    assert "\x00" not in (row.title or "")


@pytest.mark.parametrize("bad", [
    {"kind": "keylog"}, {"kind": None}, {"started_at": None}, {"started_at": "yesterday"}, {"started_at": "2026-12-01T10:00:00"},
    {"sound_sec": -1}, {"sound_sec": "²"}, {"sound_sec": 1e300}, {"title": {"a": 1}}, {"item": None},
])  # fmt: skip
async def test_wrong_shapes_are_refused(app_client, monkeypatch, db, bad):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, {**_tab(), **bad}, want=422)
    assert await _rows(db) == []


async def test_impossible_times_are_skipped_and_the_rest_is_kept(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    future = {**_tab(item="1"), "ended_at": (now() + timedelta(hours=2)).isoformat()}
    backwards = _tab(item="2", start=5, end=10)
    ancient = {**_tab(item="3"), "started_at": "1970-01-01T00:00:00Z"}
    assert (await _send(app_client, dev, future, backwards, ancient, _tab(item="4")))["stored"] == 1
    assert len(await _rows(db)) == 1


async def test_too_many_items_are_refused_at_once_and_max_is_accepted(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, *[_tab(item=str(i)) for i in range(2001)], want=422)
    assert (await _send(app_client, dev, *[_tab(item=str(i)) for i in range(2000)]))["stored"] == 2000
    assert (await _send(app_client, dev))["stored"] == 0


async def test_sound_is_never_longer_than_the_item(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(start=10, end=5, sound_sec=99999))
    (row,) = await _rows(db)
    assert 299 <= row.sound_sec <= 301


async def test_open_tabs_are_never_counted_as_work(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, *[_tab(item=str(i)) for i in range(20)])
    day = ago(11).astimezone(get_runtime_config().config.tz).date().isoformat()
    r = await app_client.get("/api/admin/reports/daily", headers=owner, params={"employee_id": "EMP-1", "date": day})
    assert r.status_code == 200, r.text
    assert (r.json()["active_min"], r.json()["top_sites"]) == (0, [])
    assert (await db.scalars(select(ActivityEvent))).all() == []


async def test_who_may_see_it(app_client, monkeypatch, db):
    owner, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab())
    for role, want in (("hr", 200), ("it", 200), ("manager", 403)):
        kw = {"crm_employee_id": "MGR-1"} if role == "manager" else {}
        headers = await make_admin(app_client, role=role, email=f"{role}@test.local", **kw)
        assert (await _day(app_client, headers)).status_code == want, role
    assert (await _day(app_client, {})).status_code == 401
    assert (await _day(app_client, dev)).status_code == 401  # a laptop can only send
    assert (await _day(app_client, owner)).json()["items"][0]["domain"] == "youtube.com"
    viewed = (await db.scalars(select(AuditLog).where(AuditLog.action == "view_open_items"))).all()
    assert len(viewed) == 3 and viewed[0].target == "employee:EMP-1"


async def test_crm_needs_the_key_and_a_linked_full_account(app_client, monkeypatch):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab())
    await make_admin(app_client, role="hr", email="hr@test.local", crm_employee_id="HR-1")
    params = {"employee_id": "EMP-1", "date": ago(11).astimezone(get_runtime_config().config.tz).date().isoformat()}
    for headers, want in (
        ({}, 401), (CRM_HEADERS, 403), ({**CRM_HEADERS, "X-Actor": "MGR-1"}, 403), ({**CRM_HEADERS, "X-Actor": "HR-1"}, 200),
    ):  # fmt: skip
        r = await app_client.get("/api/crm/open-items", headers=headers, params=params)
        assert r.status_code == want, (headers, r.text)
    assert [i["domain"] for i in r.json()["items"]] == ["youtube.com"]


async def test_search_and_filters(app_client, monkeypatch):
    owner, dev, _ = await _setup(app_client, monkeypatch)
    await _send(
        app_client, dev, _tab(item="1", title="100% cotton"), _tab(item="2", domain="gmail.com", title="Inbox"),
        {**_tab(item="svc.exe", app_name="svc.exe", domain=None, title=None), "kind": "program", "system": True},
    )  # fmt: skip

    async def found(**params):
        return sorted(i["domain"] or i["app_name"] for i in (await _day(app_client, owner, **params)).json()["items"])

    assert await found() == ["gmail.com", "youtube.com"]
    assert await found(system="true") == ["gmail.com", "svc.exe", "youtube.com"]
    assert await found(kind="program", system="true") == ["svc.exe"]
    assert await found(q="YOUTUBE") == ["youtube.com"]
    assert await found(q="%") == ["youtube.com"]  # a plain character, not "everything"
    assert await found(q="_") == []
    assert (await _day(app_client, owner, kind="keylog")).status_code == 422


async def test_an_older_agent_or_another_laptop_cannot_write_here(app_client, monkeypatch, db):
    await _setup(app_client, monkeypatch)
    await _send(app_client, {}, _tab(), want=401)
    await _send(app_client, {"Authorization": "Device nope"}, _tab(), want=401)
    assert await _rows(db) == []


async def test_old_items_are_deleted_after_open_items_days(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(item="1"), _tab(item="2"))
    old, new = await _rows(db)
    days = get_runtime_config().config.retention.open_items_days
    old.ended_at = now() - timedelta(days=days, minutes=5)
    old.started_at = old.ended_at - timedelta(minutes=5)
    new.started_at, new.ended_at = now() - timedelta(days=days - 1, minutes=9), now() - timedelta(days=days - 1)
    keep = new.id
    await db.commit()
    from app.jobs import job_purge

    await job_purge()
    db.expire_all()
    assert [r.id for r in await _rows(db)] == [keep]


async def test_another_browser_raises_one_alert(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    win = {**_tab(item="5", app_name="Firefox.EXE", domain=None), "kind": "window"}
    await _send(app_client, dev, _tab(), win)
    await _send(app_client, dev, win)
    alerts = (await db.scalars(select(Alert).where(Alert.type == "browser.other"))).all()
    assert [a.data["app"] for a in alerts] == ["firefox.exe"]


async def _browser_in_front(client, dev, minutes):
    e = {"source": "app", "app_name": "chrome.exe", "started_at": ago(minutes).isoformat(), "ended_at": now().isoformat()}
    r = await client.post("/api/agent/events", headers=dev, json={"events": [e]})
    assert r.json()["stored"] == 1, r.text


async def test_a_silent_extension_raises_an_alert_that_clears_itself(app_client, monkeypatch, db):
    from app.jobs import job_detect_offline

    async def open_alerts():
        db.expire_all()
        q = select(Alert).where(Alert.type == "extension.silent", Alert.resolved_at.is_(None))
        return len((await db.scalars(q)).all())

    _, dev, _ = await _setup(app_client, monkeypatch)
    win = {**_tab(item="5", domain=None), "kind": "window"}
    await _browser_in_front(app_client, dev, 25)
    await job_detect_offline()
    assert await open_alerts() == 0  # an older agent sends no open items at all: not the extension's fault
    await _send(app_client, dev, {**win, "ended_at": now().isoformat()})
    await job_detect_offline()
    assert await open_alerts() == 1
    await _send(app_client, dev, _tab(start=3, end=0))
    await job_detect_offline()
    assert await open_alerts() == 0


@pytest.mark.parametrize("name, values", [
    ("open_items_sec", ["0", "14", "601", "-1", "1e300", '"²"', "null"]),
    ("open_items_sample_sec", ["0", "61", "-1", '""']),
    ("open_items_enabled", ['"yes"', "1", "null"]),
    ("open_items_days", ["0", "3651", '"|"']),
])  # fmt: skip
async def test_odd_settings_are_refused_and_the_old_config_stays(app_client, config_path, name, values):
    import re

    good = config_path.read_text(encoding="utf-8")
    before = get_runtime_config().config
    for v in values:
        text, n = re.subn(rf"(?m)^(  {name}:) \S+", rf"\1 {v}", good)
        assert n == 1, name
        config_path.write_text(text, encoding="utf-8")
        try:
            get_runtime_config().load()
        except Exception:  # noqa: BLE001  (refused either way; what counts is the config in use)
            pass
        assert get_runtime_config().config == before, (name, v)


async def test_a_browser_used_only_shortly_is_no_reason_for_an_alert(app_client, monkeypatch, db):
    from app.jobs import job_detect_offline

    _, dev, _ = await _setup(app_client, monkeypatch)
    await _browser_in_front(app_client, dev, 10)
    await _send(app_client, dev, {**_tab(item="5", domain=None), "kind": "window", "ended_at": now().isoformat()})
    await job_detect_offline()
    assert await db.scalar(select(Alert).where(Alert.type == "extension.silent")) is None


async def _silent(db):
    from app.jobs import job_detect_offline

    await job_detect_offline()
    db.expire_all()
    q = select(Alert).where(Alert.type == "extension.silent", Alert.resolved_at.is_(None))
    return [a.data["apps"] for a in (await db.scalars(q)).all()]


async def test_tabs_of_another_browser_never_hide_a_silent_one(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    e = {"source": "app", "app_name": "msedge.exe", "started_at": ago(25).isoformat(), "ended_at": now().isoformat()}
    await app_client.post("/api/agent/events", headers=dev, json={"events": [e]})
    await _send(app_client, dev, {**_tab(item="5", domain=None), "kind": "window", "ended_at": now().isoformat()})
    await _send(app_client, dev, _tab(item="6", start=20, end=0))  # chrome, minimized, with the extension
    assert await _silent(db) == [["msedge.exe"]]
    await _send(app_client, dev, _tab(item="7", start=20, end=0))
    assert await _silent(db) == [["msedge.exe"]]  # still silent: chrome does not clear it
    await _send(app_client, dev, _tab(item="8", start=3, end=0, app_name="msedge.exe"))
    assert await _silent(db) == []


async def _window(client, dev, start=40):
    await _send(client, dev, {**_tab(item="5", domain=None, start=start), "kind": "window", "ended_at": now().isoformat()})


async def _front(client, dev, app, start, end=0):
    e = {"source": "app", "app_name": app, "started_at": ago(start).isoformat(), "ended_at": ago(end).isoformat()}
    r = await client.post("/api/agent/events", headers=dev, json={"events": [e]})
    assert r.json()["stored"] == 1, r.text


async def test_no_alert_just_after_the_feature_is_switched_on(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _front(app_client, dev, "chrome.exe", 29)
    await _window(app_client, dev, start=1)  # windows are known for a minute only
    assert await _silent(db) == []


async def test_a_second_silent_browser_is_added_and_one_not_used_any_more_is_dropped(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _window(app_client, dev)
    await _front(app_client, dev, "msedge.exe", 29, 10)
    assert await _silent(db) == [["msedge.exe"]]
    await _front(app_client, dev, "chrome.exe", 28, 5)
    assert await _silent(db) == [["chrome.exe", "msedge.exe"]]
    for e in (await db.scalars(select(ActivityEvent).where(ActivityEvent.app_name == "msedge.exe"))).all():
        await db.delete(e)
    await db.commit()
    assert await _silent(db) == [["chrome.exe"]]
    assert len((await db.scalars(select(Alert).where(Alert.type == "extension.silent"))).all()) == 1


async def test_a_browser_the_extension_cannot_name_is_never_silent(app_client, monkeypatch, db):
    _, dev, _ = await _setup(app_client, monkeypatch, browser_processes=["chrome.exe", "msedge.exe", "brave.exe"])
    await _window(app_client, dev)
    await _front(app_client, dev, "brave.exe", 29)
    assert await _silent(db) == []


@pytest.mark.parametrize("title, want", [
    ("app.example.com/reset?token=SECRET", "app.example.com/reset"),
    ("https://app.example.com/reset?token=SECRET - Google Chrome", "https://app.example.com/reset - Google Chrome"),
    ("app.example.com/#access_token=SECRET", "app.example.com/"),
    ("example.com?key=SECRET", "example.com"),
    ("localhost:3000/x?token=SECRET", "localhost:3000/x"),
    ("192.168.1.5:8080/a?t=SECRET - Edge", "192.168.1.5:8080/a - Edge"),
    ("view-source:https://a.com/x?t=SECRET", "view-source:https://a.com/x"),
    ("Is it lunch? Yes #1", "Is it lunch? Yes #1"),
    ("C# guide: why? | Docs", "C# guide: why? | Docs"),
    ("report.pdf", "report.pdf"),
])  # fmt: skip
async def test_a_title_that_is_an_address_never_keeps_what_comes_after_the_question_mark(
    app_client, monkeypatch, db, title, want
):
    _, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab(title=title), {**_tab(item="5", title=title, domain=None), "kind": "window"})
    assert [r.title for r in await _rows(db)] == [want, want]
    e = {
        "source": "web",
        "domain": "a.com",
        "window_title": title,
        "started_at": ago(9).isoformat(),
        "ended_at": ago(5).isoformat(),
    }
    await app_client.post("/api/agent/events", headers=dev, json={"events": [e]})
    assert (await db.scalar(select(ActivityEvent))).window_title == want


async def test_a_title_made_to_be_slow_is_not(app_client, monkeypatch, db):
    import time

    _, dev, _ = await _setup(app_client, monkeypatch)
    evil = ["a." * 5000 + "?", "a-" * 5000 + "#", "a.a/" * 3000 + "?", "1." * 4999 + "!?#"]
    started = time.perf_counter()
    await _send(app_client, dev, *[_tab(item=str(i), title=evil[i % 4]) for i in range(400)])
    assert time.perf_counter() - started < 10


async def test_devices_are_locked_in_one_order(app_client, monkeypatch, db):
    from app.services import crm_sync

    await _setup(app_client, monkeypatch)
    seen = []

    async def spy(db_, employee, start, end):
        seen.append(employee.id)
        return 0

    monkeypatch.setattr(crm_sync, "purge_outside_working", spy)
    await crm_sync._after_apply(db, {3: ago(5), 1: ago(5), 2: ago(5)})
    assert seen == [1, 2, 3]


@pytest.mark.parametrize("q", ["you%00tube", "%00youtube", "youtube%00%00"])
async def test_a_search_with_a_nul_finds_what_is_left(app_client, monkeypatch, q):
    """Postgres answers a NUL with an error (a 500); it can never be in a saved title."""
    owner, dev, _ = await _setup(app_client, monkeypatch)
    await _send(app_client, dev, _tab())
    day = ago(11).astimezone(get_runtime_config().config.tz).date().isoformat()
    r = await app_client.get(f"/api/admin/open-items?employee_id=EMP-1&date={day}&q={q}", headers=owner)
    assert r.status_code == 200 and [i["domain"] for i in r.json()["items"]] == ["youtube.com"]
