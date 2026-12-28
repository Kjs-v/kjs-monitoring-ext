from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field

from app.core.text import db_safe

# Free text that is stored: no NUL (Postgres refuses it: a 500) and no lone surrogate (not UTF-8). Cleaned BEFORE
# the str check: pydantic refuses a lone surrogate itself (a whole batch lost for one broken window title).
DbStr = Annotated[str, BeforeValidator(lambda v: db_safe(v) if isinstance(v, str) else v)]


# ---- agent -------------------------------------------------------------------
class RegisterIn(BaseModel):
    enroll_token: str
    hostname: DbStr = Field(max_length=200)
    agent_version: DbStr | None = Field(default=None, max_length=50)


class AgentStateOut(BaseModel):
    device_id: int
    state: str
    lock_event_id: int | None = None
    lock_status: str | None = None
    lock_message: str | None = None
    config: dict[str, Any]
    config_version: str
    server_time: datetime


class RegisterOut(AgentStateOut):
    device_token: str


class HeartbeatIn(BaseModel):
    agent_version: DbStr | None = Field(default=None, max_length=50)
    tray_alive: bool = True
    queue_len: int = 0


class HeartbeatOut(BaseModel):
    server_time: datetime
    state: str
    config_version: str


class EventIn(BaseModel):
    source: Literal["app", "web"]
    started_at: AwareDatetime
    ended_at: AwareDatetime
    app_name: DbStr | None = Field(default=None, max_length=500)
    window_title: DbStr | None = Field(default=None, max_length=2000)
    domain: DbStr | None = Field(default=None, max_length=500)
    url: DbStr | None = Field(default=None, max_length=4000)
    is_idle: bool = False


class EventsIn(BaseModel):
    events: list[EventIn] = Field(max_length=5000)


class OpenItemIn(BaseModel):
    kind: Literal["window", "tab", "program"]
    item: DbStr
    started_at: AwareDatetime
    ended_at: AwareDatetime
    # too long texts are cut, not refused: one odd title must never drop the whole upload
    app_name: DbStr | None = None
    title: DbStr | None = None
    domain: DbStr | None = None
    url: DbStr | None = None
    system: bool = False
    sound_sec: int = Field(default=0, ge=0, le=10**9)


class OpenItemsIn(BaseModel):
    items: list[OpenItemIn] = Field(max_length=2000)


class LockEventIn(BaseModel):
    closed_at: AwareDatetime
    reopened_at: AwareDatetime
    kind: Literal["closed", "idle"] = "closed"  # agents before 0.1.1 send none


class LockEventOut(BaseModel):
    action: Literal["lock", "none"]
    lock_event_id: int | None
    working_gap_min: float
    reason: str
    message: str | None = None
    reasons: list[str] | None = None


class UnlockRequestIn(BaseModel):
    lock_event_id: int
    reason_code: DbStr = Field(max_length=50)
    reason_text: DbStr | None = Field(default=None, max_length=1000)


class UnlockRequestOut(BaseModel):
    unlock_request_id: int
    lock_event_id: int
    status: str


# ---- decisions ---------------------------------------------------------------
class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: DbStr | None = Field(default=None, max_length=1000)


class AdminLockIn(BaseModel):
    message: DbStr | None = Field(default=None, max_length=300)  # shown on the lock screen; None = the usual text


# ---- admin -------------------------------------------------------------------
class LoginIn(BaseModel):
    email: DbStr
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    name: str


class EnrollTokenIn(BaseModel):
    crm_employee_id: str
    # None = the link never expires. It still works only once, and an admin can cancel it while unused.
    valid_hours: int | None = Field(default=72, ge=1, le=24 * 365 * 10)


class EnrollTokenOut(BaseModel):
    enroll_token: str
    crm_employee_id: str
    expires_at: datetime | None  # None = never expires
    install_command: str


class OpenEnrollTokenOut(BaseModel):
    """A link not used yet and not expired. The link itself is never kept (only its hash), so it cannot be shown again."""

    id: int
    crm_employee_id: str
    created_at: datetime
    expires_at: datetime | None


class ConfigIn(BaseModel):
    yaml: str = Field(max_length=500_000)


class ResolveIn(BaseModel):
    note: DbStr | None = None
