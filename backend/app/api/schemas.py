from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field


# ---- agent -------------------------------------------------------------------
class RegisterIn(BaseModel):
    enroll_token: str
    hostname: str = Field(max_length=200)
    agent_version: str | None = Field(default=None, max_length=50)


class AgentStateOut(BaseModel):
    device_id: int
    state: str
    lock_event_id: int | None = None
    lock_status: str | None = None
    config: dict[str, Any]
    config_version: str
    server_time: datetime


class RegisterOut(AgentStateOut):
    device_token: str


class HeartbeatIn(BaseModel):
    agent_version: str | None = Field(default=None, max_length=50)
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
    app_name: str | None = Field(default=None, max_length=500)
    window_title: str | None = Field(default=None, max_length=2000)
    domain: str | None = Field(default=None, max_length=500)
    url: str | None = Field(default=None, max_length=4000)
    is_idle: bool = False


class EventsIn(BaseModel):
    events: list[EventIn] = Field(max_length=5000)


class OpenItemIn(BaseModel):
    kind: Literal["window", "tab", "program"]
    item: str
    started_at: AwareDatetime
    ended_at: AwareDatetime
    # too long texts are cut, not refused: one odd title must never drop the whole upload
    app_name: str | None = None
    title: str | None = None
    domain: str | None = None
    url: str | None = None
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
    reason_code: str = Field(max_length=50)
    reason_text: str | None = Field(default=None, max_length=1000)


class UnlockRequestOut(BaseModel):
    unlock_request_id: int
    lock_event_id: int
    status: str


# ---- decisions ---------------------------------------------------------------
class DecisionIn(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str | None = Field(default=None, max_length=1000)


# ---- admin -------------------------------------------------------------------
class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    name: str


class EnrollTokenIn(BaseModel):
    crm_employee_id: str
    valid_hours: int = Field(default=72, ge=1, le=24 * 30)


class EnrollTokenOut(BaseModel):
    enroll_token: str
    crm_employee_id: str
    expires_at: datetime
    install_command: str


class ConfigIn(BaseModel):
    yaml: str = Field(max_length=500_000)


class ResolveIn(BaseModel):
    note: str | None = None
