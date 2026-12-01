"""Scheduled jobs. Run by `python -m app.scheduler` (prod) or inside the API in dev.

Intervals are read from config/monitoring.yaml on every cycle, so changing the
config changes the schedule without a restart.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from sqlalchemy import delete, func, select

from app.core.db import session_factory, utcnow
from app.core.runtime_config import get_runtime_config
from app.models import ActivityEvent, Alert, AuditLog, Device, DeviceState, Employee, OpenItem, Screenshot, WorkSession
from app.services.alerts import raise_alert, resolve_alerts
from app.services.attendance import minutes_in, working_intervals
from app.services.crm_client import get_crm_client
from app.services.crm_sync import delete_screenshot_files, poll_attendance, sync_employees
from app.services.lock_engine import escalate_pending
from app.services.reports import build_daily_summary

log = logging.getLogger(__name__)


async def job_poll_crm() -> None:
    async with session_factory()() as db:
        await poll_attendance(db, get_crm_client())


async def job_sync_employees() -> None:
    async with session_factory()() as db:
        await sync_employees(db, get_crm_client())


async def job_detect_offline() -> None:
    now = utcnow()
    rc = get_runtime_config()
    async with session_factory()() as db:
        devices = (await db.scalars(select(Device).where(Device.revoked_at.is_(None), Device.state == DeviceState.WORKING))).all()
        for dev in devices:
            emp = await db.get(Employee, dev.employee_id)
            cfg = rc.effective(emp.department, emp.crm_employee_id)
            offline_cut = now - timedelta(minutes=cfg.alerts.offline_after_min)
            if dev.last_seen_at is None or dev.last_seen_at < offline_cut:
                await raise_alert(
                    db,
                    "agent.offline",
                    employee_id=emp.id,
                    device_id=dev.id,
                    data={"last_seen_at": dev.last_seen_at.isoformat() if dev.last_seen_at else None},
                )
            else:
                await resolve_alerts(db, "agent.offline", device_id=dev.id)

            if cfg.tracking.enabled and cfg.tracking.screenshot_enabled:
                gap = timedelta(minutes=cfg.alerts.screenshot_gap_min)
                worked = minutes_in(await working_intervals(db, emp, now - gap, now))
                stale = dev.last_screenshot_at is None or dev.last_screenshot_at < now - gap
                if stale and worked >= cfg.alerts.screenshot_gap_min - 0.5:
                    await raise_alert(
                        db,
                        "agent.tampered",
                        employee_id=emp.id,
                        device_id=dev.id,
                        data={
                            "reason": "no_screenshots",
                            "last_screenshot_at": dev.last_screenshot_at.isoformat() if dev.last_screenshot_at else None,
                        },
                    )
                elif not stale:
                    await resolve_alerts(db, "agent.tampered", device_id=dev.id)
            if cfg.tracking.enabled and cfg.tracking.open_items_enabled:
                await _check_extension(db, dev, emp, cfg, now)
            if not dev.tray_alive:
                await raise_alert(db, "agent.tampered", employee_id=emp.id, device_id=dev.id, data={"reason": "tray_not_running"})
        await db.commit()


async def _check_extension(db, dev: Device, emp: Employee, cfg, now) -> None:
    """The browser is used but not one tab arrives: the extension is off, or was never installed."""
    minutes = cfg.alerts.extension_silent_min
    since = now - timedelta(minutes=2 * minutes)
    recent = (OpenItem.device_id == dev.id, OpenItem.ended_at > since)
    known = await db.scalar(select(func.min(OpenItem.started_at)).where(*recent, OpenItem.kind == "window"))
    if known is None:
        return  # an agent before 0.2.0, or just switched on: it can't know
    tabs = select(func.lower(OpenItem.app_name)).where(*recent, OpenItem.kind == "tab").distinct()
    working = set((await db.scalars(tabs)).all())  # browsers whose extension reports
    named = {"chrome.exe", "msedge.exe"} & {b.lower() for b in cfg.tracking.browser_processes}  # what the extension calls itself
    since = max(since, known)  # only since the laptop reports what is open
    used: dict[str, float] = {}
    spans = await db.scalars(
        select(ActivityEvent).where(
            ActivityEvent.device_id == dev.id,
            ActivityEvent.source == "app",
            ActivityEvent.is_idle.is_(False),
            ActivityEvent.ended_at > since,
            func.lower(ActivityEvent.app_name).in_(named),
        )
    )
    for e in spans:
        app = e.app_name.lower()
        used[app] = used.get(app, 0) + (e.ended_at - max(e.started_at, since)).total_seconds() / 60
    silent = sorted(app for app, m in used.items() if m >= minutes and app not in working)
    old = await db.scalar(
        select(Alert).where(Alert.type == "extension.silent", Alert.resolved_at.is_(None), Alert.device_id == dev.id)
    )
    if not silent:
        if old is not None:
            old.resolved_at = now
    elif old is None:
        await raise_alert(db, "extension.silent", employee_id=emp.id, device_id=dev.id, data={"apps": silent})
    elif (old.data or {}).get("apps") != silent:
        old.data = {"apps": silent}


async def job_escalate() -> None:
    async with session_factory()() as db:
        await escalate_pending(db)


async def job_daily_summaries() -> None:
    """Rebuild today's summary for everyone who worked today (and yesterday after midnight)."""
    rc = get_runtime_config()
    tz = rc.config.tz
    now_local = utcnow().astimezone(tz)
    days = [now_local.date()]
    if now_local.hour < 2:
        days.append(now_local.date() - timedelta(days=1))
    async with session_factory()() as db:
        since = utcnow() - timedelta(days=2)
        emp_ids = set((await db.scalars(select(WorkSession.employee_id).where(WorkSession.punch_in_at >= since))).all())
        for emp_id in emp_ids:
            emp = await db.get(Employee, emp_id)
            for day in days:
                await build_daily_summary(db, emp, day)


async def job_purge() -> None:
    cfg = get_runtime_config().config
    now = utcnow()
    async with session_factory()() as db:
        cutoff = now - timedelta(days=cfg.retention.screenshots_days)
        while True:
            shots = (await db.scalars(select(Screenshot).where(Screenshot.taken_at < cutoff).limit(500))).all()
            if not shots:
                break
            for s in shots:
                delete_screenshot_files(s)
                await db.delete(s)
            await db.commit()
        await db.execute(delete(ActivityEvent).where(ActivityEvent.ended_at < now - timedelta(days=cfg.retention.activity_days)))
        await db.execute(delete(OpenItem).where(OpenItem.ended_at < now - timedelta(days=cfg.retention.open_items_days)))
        audit_cut = now - timedelta(days=cfg.retention.audit_days)
        await db.execute(delete(AuditLog).where(AuditLog.at < audit_cut))
        await db.execute(delete(Alert).where(Alert.resolved_at.is_not(None), Alert.created_at < audit_cut))
        await db.commit()
    log.info("Retention purge done")


Job = Callable[[], Awaitable[None]]


def _jobs() -> list[tuple[str, Job, Callable[[], float]]]:
    rc = get_runtime_config()
    return [
        ("poll_crm", job_poll_crm, lambda: rc.config.crm.poll_seconds),
        ("sync_employees", job_sync_employees, lambda: rc.config.crm.employee_sync_minutes * 60),
        ("detect_offline", job_detect_offline, lambda: 60),
        ("escalate", job_escalate, lambda: 60),
        ("daily_summaries", job_daily_summaries, lambda: 15 * 60),
        ("purge", job_purge, lambda: 6 * 3600),
    ]


async def _loop(name: str, job: Job, interval: Callable[[], float]) -> None:
    while True:
        started = asyncio.get_running_loop().time()
        try:
            await job()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("Job %s failed", name)
        elapsed = asyncio.get_running_loop().time() - started
        await asyncio.sleep(max(1.0, interval() - elapsed))


def start_jobs() -> list[asyncio.Task]:
    return [asyncio.create_task(_loop(name, job, iv), name=f"job:{name}") for name, job, iv in _jobs()]
