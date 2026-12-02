"""Everything that is open on a laptop (windows, browser tabs, programs). What is *used* stays in activity_events:
an open tab is never counted as work."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import case, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import upsert_insert, utcnow
from app.core.runtime_config import get_runtime_config
from app.models import Device, Employee, OpenItem
from app.services.activity import clean_link, clean_title
from app.services.alerts import raise_alert
from app.services.attendance import working_intervals

LONGEST = timedelta(hours=48)  # a security limit: one item, between two days without a restart
MAX_ROWS = 5000  # one person's day on a page; a security limit


@dataclass
class IncomingItem:
    kind: str  # window | tab | program
    item: str  # which window / tab / program, so the same page in two tabs stays two items
    started_at: datetime
    ended_at: datetime
    app_name: str | None = None
    title: str | None = None
    domain: str | None = None
    url: str | None = None
    system: bool = False
    sound_sec: int = 0


def _text(value: str | None, limit: int) -> str | None:
    """What the database can hold: no NUL, no half emoji, never too long."""
    if not value:
        return None
    value = value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return value[:limit].strip() or None


def _share(sound_sec: int, started: datetime, ended: datetime, s: datetime, e: datetime) -> int:
    """The part of the sound that falls into [s, e): never counted twice when an item is cut."""
    total = (ended - started).total_seconds()
    return int(min(sound_sec, total) * (e - s).total_seconds() / total) if total > 0 else 0


async def ingest_open_items(db: AsyncSession, device: Device, items: list[IncomingItem]) -> int:
    """One row per open item and working interval. Sent again while it stays open: only its end moves forward, so a
    retry, a late part or a restart never doubles or shrinks it."""
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    t = cfg.tracking
    if not items or not t.enabled or not t.open_items_enabled:
        return 0
    latest = utcnow() + timedelta(minutes=5)
    valid = [
        i
        for i in items
        if i.started_at < i.ended_at <= latest
        and i.ended_at - i.started_at <= LONGEST
        and (i.kind != "program" or t.background_programs)
    ]
    if not valid:
        return 0
    # A break that is applied at this moment (purge_outside_working) comes first or after, never in between: it would
    # cut these items and this upload, still without the break, would make them longer again.
    await db.execute(select(Device.id).where(Device.id == device.id).with_for_update(key_share=True))
    intervals = await working_intervals(db, emp, min(i.started_at for i in valid), max(i.ended_at for i in valid))
    blocked = {b.lower() for b in t.other_browsers}
    rows: dict[tuple, dict] = {}
    others: set[str] = set()
    for i in valid:
        app, title, domain = _text(i.app_name, 200), _text(clean_title(i.title, 500), 500), _text((i.domain or "").lower(), 255)
        url = clean_link(_text(i.url, 4000)) if i.kind == "tab" and t.record_links else None
        identity = "\x1f".join(x or "" for x in (i.kind, _text(i.item, 200), app, title, domain, url))
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        for iv in intervals:
            s, e = max(i.started_at, iv.start), min(i.ended_at, iv.end)
            if e <= s:
                continue
            if app and app.lower() in blocked:
                others.add(app.lower())
            old = rows.get((key, s))
            rows[key, s] = {
                "device_id": device.id, "key": key, "kind": i.kind, "app_name": app, "title": title, "domain": domain,
                "url": url, "system": i.system, "started_at": s, "ended_at": max(e, old["ended_at"]) if old else e,
                "sound_sec": max(_share(i.sound_sec, i.started_at, i.ended_at, s, e), old["sound_sec"] if old else 0),
            }  # fmt: skip
    values = list(rows.values())
    for n in range(0, len(values), 500):  # SQLite and Postgres limit the parameters of one statement
        stmt = upsert_insert(db)(OpenItem).values(values[n : n + 500])
        new = stmt.excluded
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["device_id", "key", "started_at"],
                set_={
                    "ended_at": case((new.ended_at > OpenItem.ended_at, new.ended_at), else_=OpenItem.ended_at),
                    "sound_sec": case((new.sound_sec > OpenItem.sound_sec, new.sound_sec), else_=OpenItem.sound_sec),
                },
            )
        )
    for app in sorted(others):
        await raise_alert(db, "browser.other", employee_id=emp.id, device_id=device.id, data={"app": app})
        break  # one open alert per laptop is enough
    await db.commit()
    return len(values)


async def day_items(
    db: AsyncSession, device_ids: list[int], start: datetime, end: datetime, kind: str | None, q: str | None, system: bool
) -> dict:
    where = [
        OpenItem.device_id.in_(device_ids),
        OpenItem.started_at >= start - LONGEST,
        OpenItem.started_at < end,
        OpenItem.ended_at > start,
    ]
    if kind:
        where.append(OpenItem.kind == kind)
    if not system:
        where.append(OpenItem.system.is_(False))
    q = (q or "").replace("\x00", "")  # Postgres has no NUL
    if q:
        columns = (OpenItem.app_name, OpenItem.title, OpenItem.domain, OpenItem.url)
        where.append(or_(*(c.icontains(q, autoescape=True) for c in columns)))
    found = (await db.scalars(select(OpenItem).where(*where).order_by(OpenItem.started_at.desc()).limit(MAX_ROWS))).all()
    return {
        "cut": len(found) == MAX_ROWS,
        "items": [
            {
                "kind": i.kind,
                "app_name": i.app_name,
                "title": i.title,
                "domain": i.domain,
                "url": i.url,
                "system": i.system,
                "sound_sec": _share(i.sound_sec, i.started_at, i.ended_at, max(i.started_at, start), min(i.ended_at, end)),
                "started_at": max(i.started_at, start),
                "ended_at": min(i.ended_at, end),
            }
            for i in reversed(found)
        ],
    }
