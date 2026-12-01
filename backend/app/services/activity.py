"""Activity ingestion and productivity categorisation."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from fnmatch import fnmatch
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import utcnow
from app.core.runtime_config import MonitoringConfig, get_runtime_config
from app.models import ActivityEvent, Device, Employee
from app.services.attendance import working_intervals


def _domain_matches(domain: str, pattern: str) -> bool:
    d, p = domain.lower().lstrip("."), pattern.lower().lstrip(".")
    if p.startswith("www."):
        p = p[4:]
    if d.startswith("www."):
        d = d[4:]
    return d == p or d.endswith("." + p)


def categorize(cfg: MonitoringConfig, department: str | None, source: str, app_name: str | None, domain: str | None) -> str:
    rules = cfg.categories.rules
    ordered = [r for r in rules if r.department and r.department == department] + [r for r in rules if not r.department]
    for r in ordered:
        if r.match == "app" and source == "app" and app_name and fnmatch(app_name.lower(), r.pattern.lower()):
            return r.category
        if r.match == "domain" and domain and _domain_matches(domain, r.pattern):
            return r.category
    return cfg.categories.default


def clean_link(url: str | None) -> str | None:
    """scheme://host[:port]/path of a website, or None. Never the login, query or fragment: they can hold secrets."""
    try:
        u = urlsplit(url or "")
        if u.scheme not in ("http", "https") or not u.hostname:
            return None
        host = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
        return f"{u.scheme}://{host}{f':{u.port}' if u.port else ''}{u.path}"[:1000]
    except ValueError:
        return None


# A page that has no title (yet) shows its address as title.
_ADDRESS = re.compile(r"(?<![\w.-])((?:https?://)?(?:localhost|[\w-]{1,63}(?:\.[\w-]{1,63}){1,8})(?::\d{1,5})?(?:/[^\s?#]*)?)[?#]\S+")


def clean_title(title: str | None, limit: int) -> str | None:
    """Never what follows ? or # of an address in a title: it can hold a password-reset key (as in clean_link)."""
    title = (title or "")[: limit * 2]
    if "?" in title or "#" in title:
        title = _ADDRESS.sub(r"\1", title)
    return title[:limit] or None


@dataclass
class IncomingEvent:
    source: str
    started_at: datetime
    ended_at: datetime
    app_name: str | None = None
    window_title: str | None = None
    domain: str | None = None
    url: str | None = None
    is_idle: bool = False


async def ingest_events(db: AsyncSession, device: Device, events: list[IncomingEvent]) -> int:
    """Store events, keeping only the parts that fall inside working time."""
    if not events:
        return 0
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    if not cfg.tracking.enabled:
        return 0
    now = utcnow()
    valid = [
        e
        for e in events
        if e.ended_at > e.started_at
        and e.ended_at <= now + timedelta(minutes=5)
        and e.ended_at - e.started_at <= timedelta(hours=12)
    ]
    if not valid:
        return 0
    start = min(e.started_at for e in valid)
    end = max(e.ended_at for e in valid)
    intervals = await working_intervals(db, emp, start, end)
    # Retried uploads (timeout after the server committed) must not double-count: skip spans already stored.
    rows = await db.execute(
        select(
            ActivityEvent.source, ActivityEvent.started_at, ActivityEvent.ended_at, ActivityEvent.app_name, ActivityEvent.domain
        ).where(ActivityEvent.device_id == device.id, ActivityEvent.started_at >= start, ActivityEvent.started_at <= end)
    )
    seen = {tuple(r) for r in rows}
    stored = 0
    for e in valid:
        category = None if e.is_idle else categorize(cfg, emp.department, e.source, e.app_name, e.domain)
        url = clean_link(e.url) if e.source == "web" and cfg.tracking.record_links else None
        for iv in intervals:
            s, t = max(e.started_at, iv.start), min(e.ended_at, iv.end)
            if t <= s:
                continue
            app_name = (e.app_name or None) and e.app_name[:200]
            domain = (e.domain or None) and e.domain.lower()[:255]
            key = (e.source, s, t, app_name, domain)
            if key in seen:
                continue
            seen.add(key)
            db.add(
                ActivityEvent(
                    device_id=device.id,
                    started_at=s,
                    ended_at=t,
                    source=e.source,
                    app_name=app_name,
                    window_title=clean_title(e.window_title, 500),
                    domain=domain,
                    url=url,
                    is_idle=e.is_idle,
                    category=category,
                )
            )
            stored += 1
    await db.commit()
    return stored
