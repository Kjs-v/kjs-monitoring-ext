"""Reading attendance and employees from the company CRM (polling).

CRM_MODE=api  -> CrmApiClient  (CRM exposes the endpoints in ARCHITECTURE §7.3)
CRM_MODE=db   -> CrmDbClient   (read-only DB access; to be written once the CRM schema is known)
CRM_MODE=fake -> FakeCrmClient (in-memory; for development and tests)
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal, Protocol

import httpx

from app.core.settings import get_settings

log = logging.getLogger(__name__)

EventType = Literal["punch_in", "punch_out", "break_start", "break_end", "leave"]


@dataclass(frozen=True)
class AttendanceChange:
    id: str
    employee_id: str
    event: EventType
    at: datetime
    break_type: str | None = None


@dataclass
class AttendanceBatch:
    changes: list[AttendanceChange]
    cursor: str


@dataclass
class CrmEmployee:
    employee_id: str
    name: str
    email: str | None = None
    department: str | None = None
    manager_id: str | None = None
    backup_approver_id: str | None = None
    status: str = "active"


class CrmError(Exception):
    pass


class CrmClient(Protocol):
    async def attendance_changes(self, cursor: str | None) -> AttendanceBatch: ...
    async def attendance_for(self, employee_id: str, start: datetime, end: datetime) -> list[AttendanceChange]: ...
    async def employees(self) -> list[CrmEmployee]: ...


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise CrmError(f"CRM timestamp without timezone: {value}")
    return dt.astimezone(UTC)


def _parse_change(item: dict) -> AttendanceChange:
    return AttendanceChange(
        id=str(item["id"]),
        employee_id=str(item["employee_id"]),
        event=item["event"],
        at=_parse_dt(item["at"]),
        break_type=item.get("break_type"),
    )


def _checked(value: object, limit: int) -> str:
    """What the crm_events columns can hold (Postgres has no NUL and refuses longer texts)."""
    if not isinstance(value, str) or not 0 < len(value) <= limit or "\x00" in value:
        raise ValueError(f"not a text of 1-{limit} characters: {value!r:.80}")
    value.encode("utf-8")  # half an emoji: UnicodeEncodeError is a ValueError
    return value


def _checked_change(item: dict) -> AttendanceChange:
    if item["id"] is None or item["employee_id"] is None:
        raise ValueError("no id")
    ch = _parse_change(item)
    _checked(ch.id, 100), _checked(ch.employee_id, 64), _checked(ch.event, 30)
    if ch.break_type is not None and ch.break_type != "":
        _checked(ch.break_type, 50)
    return ch


WRONG = (KeyError, TypeError, ValueError, AttributeError, OverflowError, CrmError)


def _parse_changes(data: object, skip_wrong: bool = False) -> list[AttendanceChange]:
    """A wrong answer is a CRM failure like any other, never a crash (a lock report would be retried for ever).
    `skip_wrong`: the feed for everyone goes on without the wrong event, or it would stop at it for good."""
    if not isinstance(data, dict):
        raise CrmError("CRM answered without an object")
    items = data.get("changes", [])
    if not isinstance(items, list):
        raise CrmError("CRM answered without a list of changes")
    changes = []
    for item in items:
        try:
            changes.append(_checked_change(item))
        except WRONG as e:
            if not skip_wrong:
                raise CrmError(f"CRM answered with a wrong change: {e!r}") from e
            log.warning("CRM event skipped: %r", e)
    return changes


def parse_employee(e: dict) -> CrmEmployee:
    return CrmEmployee(
        employee_id=str(e["employee_id"]),
        name=e["name"],
        email=e.get("email"),
        department=e.get("department"),
        manager_id=str(e["manager_id"]) if e.get("manager_id") else None,
        backup_approver_id=str(e["backup_approver_id"]) if e.get("backup_approver_id") else None,
        status=e.get("status", "active"),
    )


def parse_change(item: dict) -> AttendanceChange:
    """Public name of _parse_change, for the push endpoint."""
    return _parse_change(item)


class CrmApiClient:
    def __init__(self, base_url: str, api_key: str, timeout: float = 10.0, transport: httpx.AsyncBaseTransport | None = None):
        if not base_url:
            raise CrmError("CRM_BASE_URL is not set")
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"X-Api-Key": api_key, "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )

    async def _get(self, path: str, params: dict) -> dict | list:
        try:
            r = await self._client.get(path, params=params)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError, RecursionError) as e:
            raise CrmError(f"GET {path} failed: {e}") from e

    async def attendance_changes(self, cursor: str | None) -> AttendanceBatch:
        since = cursor or (datetime.now(UTC) - timedelta(days=1)).isoformat()
        data = await self._get("/api/attendance/changes", {"since": since})
        changes = _parse_changes(data, skip_wrong=True)
        assert isinstance(data, dict)
        return AttendanceBatch(changes=changes, cursor=data.get("server_time") or since)

    async def attendance_for(self, employee_id: str, start: datetime, end: datetime) -> list[AttendanceChange]:
        data = await self._get(
            "/api/attendance/events",
            {"employee_id": employee_id, "from": start.isoformat(), "to": end.isoformat()},
        )
        return _parse_changes(data)

    async def employees(self) -> list[CrmEmployee]:
        data = await self._get("/api/employees", {})
        items = data.get("employees", []) if isinstance(data, dict) else data
        return [parse_employee(e) for e in items]


class CrmDbClient:
    """Read-only access to the CRM database. Implement once the CRM schema is shared."""

    def __init__(self, db_url: str):
        self.db_url = db_url

    async def attendance_changes(self, cursor: str | None) -> AttendanceBatch:
        raise CrmError("CrmDbClient not implemented yet: share the CRM attendance table schema")

    async def attendance_for(self, employee_id: str, start: datetime, end: datetime) -> list[AttendanceChange]:
        raise CrmError("CrmDbClient not implemented yet")

    async def employees(self) -> list[CrmEmployee]:
        raise CrmError("CrmDbClient not implemented yet")


@dataclass
class FakeCrmClient:
    """In-memory CRM used in development (CRM_MODE=fake) and tests."""

    events: list[AttendanceChange] = field(default_factory=list)
    people: list[CrmEmployee] = field(default_factory=list)
    fail: bool = False
    _seq: int = 0

    def add(self, employee_id: str, event: EventType, at: datetime, break_type: str | None = None) -> AttendanceChange:
        self._seq += 1
        ch = AttendanceChange(
            id=f"fake-{self._seq}-{uuid.uuid4().hex[:6]}", employee_id=employee_id, event=event, at=at, break_type=break_type
        )
        self.events.append(ch)
        return ch

    async def attendance_changes(self, cursor: str | None) -> AttendanceBatch:
        if self.fail:
            raise CrmError("fake CRM down")
        start = int(cursor or 0)
        return AttendanceBatch(changes=self.events[start:], cursor=str(len(self.events)))

    async def attendance_for(self, employee_id: str, start: datetime, end: datetime) -> list[AttendanceChange]:
        if self.fail:
            raise CrmError("fake CRM down")
        return [e for e in self.events if e.employee_id == employee_id and start - timedelta(days=1) <= e.at <= end]

    async def employees(self) -> list[CrmEmployee]:
        if self.fail:
            raise CrmError("fake CRM down")
        return list(self.people)


_client: CrmClient | None = None


def get_crm_client() -> CrmClient:
    global _client
    if _client is None:
        s = get_settings()
        if s.crm_mode == "api":
            _client = CrmApiClient(s.crm_base_url, s.crm_api_key, s.crm_timeout_seconds)
        elif s.crm_mode == "db":
            _client = CrmDbClient(s.crm_db_url)
        else:
            _client = FakeCrmClient()
    return _client


def set_crm_client(client: CrmClient | None) -> None:
    global _client
    _client = client
