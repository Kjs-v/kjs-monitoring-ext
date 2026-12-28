"""Database tables. See docs/ARCHITECTURE.md §6."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, Numeric, SmallInteger, String, Text, UniqueConstraint, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, BigIntPK, UTCDateTime, utcnow

JSONType = JSON().with_variant(JSONB(), "postgresql")


class DeviceState(StrEnum):
    OFF_DUTY = "OFF_DUTY"
    WORKING = "WORKING"
    BREAK = "BREAK"
    MEETING = "MEETING"  # a CRM break of a meeting type: not tracked, never locked, counted as productive
    LOCKED = "LOCKED"


class LockStatus(StrEnum):
    LOCKED = "locked"  # locked, no request yet
    PENDING = "pending"  # unlock requested, waiting for admin
    APPROVED = "approved"
    REJECTED = "rejected"  # still locked; employee may request again
    RELEASED = "released"  # released automatically (punch-out)
    RECORDED = "recorded"  # gap logged but not locked (employee not working at reopen)


class Role(StrEnum):
    OWNER = "owner"
    HR = "hr"
    IT = "it"
    MANAGER = "manager"


# --------------------------------------------------------------------------- people
class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    crm_employee_id: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str | None] = mapped_column(String(200))
    department: Mapped[str | None] = mapped_column(String(100))
    manager_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    backup_approver_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | exited
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

    devices: Mapped[list[Device]] = relationship(back_populates="employee")


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    hostname: Mapped[str] = mapped_column(String(200))
    device_token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    agent_version: Mapped[str | None] = mapped_column(String(50))
    state: Mapped[str] = mapped_column(String(20), default=DeviceState.OFF_DUTY)
    last_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_screenshot_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    tray_alive: Mapped[bool] = mapped_column(Boolean, default=True)
    enrolled_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    employee: Mapped[Employee] = relationship(back_populates="devices")


class EnrollToken(Base):
    __tablename__ = "enroll_tokens"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_by: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # None = never expires
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"))


# --------------------------------------------------------------------------- attendance (from CRM)
class CrmEvent(Base):
    """Raw attendance events received from the CRM (idempotency + audit)."""

    __tablename__ = "crm_events"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    crm_event_id: Mapped[str] = mapped_column(String(100), unique=True)
    crm_employee_id: Mapped[str] = mapped_column(String(64), index=True)
    event: Mapped[str] = mapped_column(String(30))  # punch_in | punch_out | break_start | break_end | leave
    at: Mapped[datetime] = mapped_column(UTCDateTime)
    break_type: Mapped[str | None] = mapped_column(String(50))
    received_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # NULL: the person was not known yet; applied once they are (crm_sync.apply_pending_events)
    applied_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    __table_args__ = (
        Index(
            "ix_crm_events_pending",
            "crm_employee_id",
            postgresql_where=text("applied_at IS NULL"),
            sqlite_where=text("applied_at IS NULL"),
        ),
    )


class WorkSession(Base):
    __tablename__ = "work_sessions"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    punch_in_at: Mapped[datetime] = mapped_column(UTCDateTime)
    punch_out_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    breaks: Mapped[list[Break]] = relationship(back_populates="work_session", order_by="Break.start_at")

    __table_args__ = (Index("ix_work_sessions_emp_in", "employee_id", "punch_in_at"),)


class Break(Base):
    __tablename__ = "breaks"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    work_session_id: Mapped[int] = mapped_column(ForeignKey("work_sessions.id"), index=True)
    type: Mapped[str | None] = mapped_column(String(50))
    start_at: Mapped[datetime] = mapped_column(UTCDateTime)
    end_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    work_session: Mapped[WorkSession] = relationship(back_populates="breaks")


class CrmSyncState(Base):
    __tablename__ = "crm_sync_state"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    cursor: Mapped[str | None] = mapped_column(Text)
    last_ok_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)


# --------------------------------------------------------------------------- activity
class ActivityEvent(Base):
    __tablename__ = "activity_events"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)
    source: Mapped[str] = mapped_column(String(10))  # app | web
    app_name: Mapped[str | None] = mapped_column(String(200))
    window_title: Mapped[str | None] = mapped_column(String(500))
    domain: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(1000))  # only with tracking.record_links
    is_idle: Mapped[bool] = mapped_column(Boolean, default=False)
    category: Mapped[str | None] = mapped_column(String(20))

    __table_args__ = (Index("ix_activity_device_started", "device_id", "started_at"),)


class OpenItem(Base):
    """Something that is (or was) open: a window, a browser tab or a program. Never counted as work."""

    __tablename__ = "open_items"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    key: Mapped[str] = mapped_column(String(64))  # what it is: kind, item, app, title, site
    kind: Mapped[str] = mapped_column(String(10))  # window | tab | program
    app_name: Mapped[str | None] = mapped_column(String(200))
    title: Mapped[str | None] = mapped_column(String(500))
    domain: Mapped[str | None] = mapped_column(String(255))
    url: Mapped[str | None] = mapped_column(String(1000))  # only with tracking.record_links
    system: Mapped[bool] = mapped_column(Boolean, default=False)  # a Windows service, not the person's program
    sound_sec: Mapped[int] = mapped_column(Integer, default=0)  # how long it played sound
    started_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ended_at: Mapped[datetime] = mapped_column(UTCDateTime)

    __table_args__ = (
        UniqueConstraint("device_id", "key", "started_at", name="uq_open_items_device_key_start"),
        Index("ix_open_items_device_started", "device_id", "started_at"),
        Index("ix_open_items_ended", "ended_at"),
    )


class Screenshot(Base):
    __tablename__ = "screenshots"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"))
    taken_at: Mapped[datetime] = mapped_column(UTCDateTime)
    storage_path: Mapped[str] = mapped_column(String(500))
    thumb_path: Mapped[str] = mapped_column(String(500))
    monitor_count: Mapped[int] = mapped_column(SmallInteger, default=1)
    monitor: Mapped[int | None] = mapped_column(SmallInteger)  # 1 = first; None = all monitors in this picture
    size_kb: Mapped[int] = mapped_column(Integer)

    __table_args__ = (Index("ix_screenshots_device_taken", "device_id", "taken_at"),)


# --------------------------------------------------------------------------- locks
class LockEvent(Base):
    __tablename__ = "lock_events"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("devices.id"), index=True)
    closed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    reopened_at: Mapped[datetime] = mapped_column(UTCDateTime)
    working_gap_min: Mapped[float] = mapped_column(Numeric(7, 1))
    status: Mapped[str] = mapped_column(String(20))
    # closed (laptop shut or off) | idle (no input in one stretch) | idle_daily (idle added up over the day) |
    # admin (locked by hand). Empty on locks from before this column.
    kind: Mapped[str | None] = mapped_column(String(20))
    message: Mapped[str | None] = mapped_column(String(300))  # kind admin: the admin's own text for the lock screen
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    unlocked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)

    device: Mapped[Device] = relationship()
    requests: Mapped[list[UnlockRequest]] = relationship(back_populates="lock_event", order_by="UnlockRequest.id")

    __table_args__ = (UniqueConstraint("device_id", "closed_at", name="uq_lock_events_device_closed"),)


class UnlockRequest(Base):
    __tablename__ = "unlock_requests"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    lock_event_id: Mapped[int] = mapped_column(ForeignKey("lock_events.id"), index=True)
    reason_code: Mapped[str] = mapped_column(String(50))
    reason_text: Mapped[str | None] = mapped_column(String(1000))
    requested_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    escalated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decided_by_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admin_users.id"))
    decided_by_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    decision: Mapped[str | None] = mapped_column(String(20))  # approved | rejected | released (checked out first)
    comment: Mapped[str | None] = mapped_column(String(1000))

    lock_event: Mapped[LockEvent] = relationship(back_populates="requests")


# --------------------------------------------------------------------------- reports & alerts
class DailySummary(Base):
    __tablename__ = "daily_summaries"

    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    date: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD in config timezone
    worked_min: Mapped[int] = mapped_column(Integer, default=0)
    active_min: Mapped[int] = mapped_column(Integer, default=0)
    idle_min: Mapped[int] = mapped_column(Integer, default=0)
    productive_min: Mapped[int] = mapped_column(Integer, default=0)
    unproductive_min: Mapped[int] = mapped_column(Integer, default=0)
    neutral_min: Mapped[int] = mapped_column(Integer, default=0)
    productive_pct: Mapped[float | None] = mapped_column(Numeric(5, 2))
    unaccounted_min: Mapped[int] = mapped_column(Integer, default=0)
    lock_count: Mapped[int] = mapped_column(Integer, default=0)
    # Meetings (and locks approved as a meeting or client visit): part of worked_min and productive_min.
    meeting_min: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    screenshot_count: Mapped[int] = mapped_column(Integer, default=0)
    top_apps: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType)
    top_sites: Mapped[list[dict[str, Any]] | None] = mapped_column(JSONType)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class Alert(Base):
    __tablename__ = "alerts"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    type: Mapped[str] = mapped_column(String(50))  # lock.requested | agent.offline | agent.tampered | crm.sync_failed
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)


# --------------------------------------------------------------------------- admin
class AdminUser(Base):
    __tablename__ = "admin_users"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))  # managers: their employee row
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(BigIntPK, primary_key=True)
    actor: Mapped[str] = mapped_column(String(200))  # "admin:3" | "crm:EMP-7" | "system"
    action: Mapped[str] = mapped_column(String(50))
    target: Mapped[str | None] = mapped_column(String(200))
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    ip: Mapped[str | None] = mapped_column(String(64))
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
