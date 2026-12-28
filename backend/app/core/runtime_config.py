"""Central runtime configuration (config/monitoring.yaml).

* Validated with Pydantic; an invalid file never replaces the last good one.
* Watched for changes; listeners are notified so laptops get the new config.
* Per-department and per-employee overrides are deep-merged on top of the base.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

log = logging.getLogger(__name__)

Category = Literal["productive", "neutral", "unproductive"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TrackingConfig(_Strict):
    enabled: bool = True
    screenshot_enabled: bool = True
    screenshot_interval_min: int = Field(10, ge=1, le=240)
    screenshot_jitter_sec: int = Field(30, ge=0, le=600)
    screenshot_quality: int = Field(70, ge=1, le=100)
    screenshot_max_width: int = Field(1920, ge=320, le=7680)
    screenshot_per_monitor: bool = Field(False, strict=True)  # one picture per monitor, not all in one
    activity_sample_sec: int = Field(10, ge=1, le=300)
    activity_batch_sec: int = Field(120, ge=10, le=3600)
    record_links: bool = False  # also record page links (without login, ?query and #fragment)
    open_items_enabled: bool = Field(False, strict=True)  # every open window and tab, not only the one in front
    open_items_sample_sec: int = Field(2, ge=1, le=60)
    open_items_sec: int = Field(60, ge=15, le=600)  # how often they are uploaded
    background_programs: bool = Field(False, strict=True)  # programs without a window too
    idle_threshold_min: int = Field(5, ge=1, le=120)
    heartbeat_sec: int = Field(120, ge=15, le=3600)
    browser_processes: list[str] = ["chrome.exe", "msedge.exe"]
    other_browsers: list[str] = ["firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "tor.exe", "duckduckgo.exe"]


class AttendanceConfig(_Strict):
    pause_break_types: list[str] = ["*"]
    # CRM break types that are meetings: always paused, never locked, and counted as productive working time.
    meeting_break_types: list[str] = ["meeting"]
    # A lock whose unlock was approved for one of these reasons: the locked time counts as a meeting.
    meeting_unlock_reasons: list[str] = ["meeting", "client_visit"]

    def is_meeting(self, break_type: str | None) -> bool:
        return (break_type or "") in self.meeting_break_types

    def pauses(self, break_type: str | None) -> bool:
        return "*" in self.pause_break_types or (break_type or "") in self.pause_break_types or self.is_meeting(break_type)


class LockConfig(_Strict):
    enabled: bool = True
    threshold_min: int = Field(20, ge=1, le=600)
    idle_lock_min: int = Field(0, ge=0, le=600)  # 0 = off
    idle_lock_always: bool = Field(False, strict=True)  # idle locks on a break, off duty and without the CRM too
    # Idle time in working hours added up over the day: past this many minutes the laptop locks (0 = off) ...
    idle_daily_limit_min: int = Field(0, ge=0, le=1440)
    # ... and once over it, locks again after every this many more idle minutes since the last unlock.
    idle_daily_step_min: int = Field(15, ge=1, le=600)
    idle_daily_message: str = "Your idle time today is over {limit} minutes. Ask your admin to approve the unlock."
    escalate_after_min: int = Field(10, ge=1, le=1440)
    release_on_punch_out: bool = True
    lock_when_crm_unreachable: bool = False
    reasons: list[str] = ["meeting", "client_visit", "power_cut", "system_issue", "other"]
    message: str = "This laptop was closed for more than {threshold} minutes during working time."
    idle_message: str = "No mouse or keyboard use for {threshold} minutes. Ask your admin to approve the unlock."

    admin_message: str = "An admin locked this laptop. Ask your admin to unlock it."  # when the admin typed no text

    @field_validator("reasons")
    @classmethod
    def _non_empty(cls, v: list[str]) -> list[str]:
        if not v:
            raise ValueError("at least one reason is required")
        return v

    @field_validator("message", "idle_message")
    @classmethod
    def _formats(cls, v: str) -> str:
        # Filled in with .format(threshold=...) for every laptop: a typo ("{treshold}", a lone "{") would otherwise
        # pass here and break every /state and heartbeat.
        try:
            v.format(threshold=1)
        except (KeyError, IndexError, ValueError, AttributeError, TypeError) as e:
            raise ValueError(f"only {{threshold}} can be used here (write {{{{ and }}}} for braces): {e!r}") from None
        return v

    @field_validator("idle_daily_message")
    @classmethod
    def _daily_formats(cls, v: str) -> str:
        # Filled in with .format(limit=...) when the daily idle lock fires: a typo would fail that lock and every /state.
        try:
            v.format(limit=1)
        except (KeyError, IndexError, ValueError, AttributeError, TypeError) as e:
            raise ValueError(f"only {{limit}} can be used here (write {{{{ and }}}} for braces): {e!r}") from None
        return v


class CrmConfig(_Strict):
    poll_seconds: int = Field(30, ge=5, le=3600)
    employee_sync_minutes: int = Field(15, ge=1, le=1440)


class AlertsConfig(_Strict):
    offline_after_min: int = Field(10, ge=1, le=1440)
    screenshot_gap_min: int = Field(25, ge=1, le=1440)
    extension_silent_min: int = Field(15, ge=5, le=1440)  # browser used this long without one tab -> alert


class RetentionConfig(_Strict):
    screenshots_days: int = Field(15, ge=1, le=3650)
    activity_days: int = Field(365, ge=1, le=3650)
    open_items_days: int = Field(90, ge=1, le=3650)
    audit_days: int = Field(730, ge=1, le=3650)


class CategoryRule(_Strict):
    match: Literal["app", "domain"]
    pattern: str
    category: Category
    department: str | None = None


class CategoriesConfig(_Strict):
    default: Category = "neutral"
    rules: list[CategoryRule] = []


class Overrides(_Strict):
    departments: dict[str, dict[str, Any]] = {}
    employees: dict[str, dict[str, Any]] = {}


class MonitoringConfig(_Strict):
    timezone: str = "Asia/Kolkata"
    tracking: TrackingConfig = TrackingConfig()
    attendance: AttendanceConfig = AttendanceConfig()
    lock: LockConfig = LockConfig()
    crm: CrmConfig = CrmConfig()
    alerts: AlertsConfig = AlertsConfig()
    retention: RetentionConfig = RetentionConfig()
    categories: CategoriesConfig = CategoriesConfig()
    overrides: Overrides = Overrides()

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        try:
            ZoneInfo(v)
        except Exception as e:  # noqa: BLE001  (ZoneInfoNotFoundError, ValueError)
            raise ValueError(f"unknown timezone {v!r}") from e
        return v

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def agent_payload(self) -> dict[str, Any]:
        """The part of the config a laptop needs."""
        return {
            "tracking": self.tracking.model_dump(),
            "lock": {
                "enabled": self.lock.enabled,
                "threshold_min": self.lock.threshold_min,
                "idle_lock_min": self.lock.idle_lock_min,
                "idle_lock_always": self.lock.idle_lock_always,
                "idle_message": self.lock.idle_message.format(threshold=self.lock.idle_lock_min),
                "reasons": self.lock.reasons,
                "message": self.lock.message.format(threshold=self.lock.threshold_min),
            },
            "timezone": self.timezone,
        }


class ConfigError(Exception):
    def __init__(self, message: str, details: Any = None):
        super().__init__(message)
        self.details = details


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def parse_config_text(text: str) -> tuple[MonitoringConfig, dict[str, Any]]:
    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML syntax error: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError("Top level of the config must be a mapping")
    try:
        cfg = MonitoringConfig.model_validate(raw)
    except ValidationError as e:
        raise ConfigError("Config validation failed", _errors(e)) from e
    _check_payload(cfg, "Config")
    # Validate every override by building its effective config.
    base = cfg.model_dump(exclude={"overrides"})
    for scope, entries in (("departments", cfg.overrides.departments), ("employees", cfg.overrides.employees)):
        for name, ov in entries.items():
            try:
                eff = MonitoringConfig.model_validate(deep_merge(base, ov))
            except ValidationError as e:
                raise ConfigError(f"Invalid override overrides.{scope}.{name}", _errors(e)) from e
            _check_payload(eff, f"Override overrides.{scope}.{name}")
    return cfg, raw


def _errors(e: ValidationError) -> list[dict[str, Any]]:
    """The errors as JSON can carry them (a validator's ValueError becomes its text)."""
    return json.loads(e.json(include_url=False))


def _check_payload(cfg: MonitoringConfig, what: str) -> None:
    """What every laptop is sent must be buildable, or the file is refused (not every /state failing later)."""
    try:
        cfg.agent_payload()
    except Exception as e:  # noqa: BLE001
        raise ConfigError(f"{what}: the laptop settings can't be built: {e!r}") from e


Listener = Callable[["RuntimeConfig"], Awaitable[None]]


class RuntimeConfig:
    """Holds the current config and reloads it when the file changes."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.config: MonitoringConfig = MonitoringConfig()
        self.text: str = ""
        self.version: str = ""
        self.last_error: ConfigError | None = None
        self._mtime: float | None = None
        self._listeners: list[Listener] = []
        self._effective_cache: dict[tuple[str | None, str | None], MonitoringConfig] = {}

    # ---- loading -----------------------------------------------------------
    def load(self) -> bool:
        """(Re)load from disk. Returns True if a new valid config was applied."""
        try:
            stat = self.path.stat()
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self.last_error = ConfigError(f"Config file not found: {self.path}")
            log.error("%s (using defaults)", self.last_error)
            return False
        self._mtime = stat.st_mtime
        version = hashlib.sha256(text.encode()).hexdigest()[:12]
        if version == self.version:
            return False
        try:
            cfg, _ = parse_config_text(text)
        except ConfigError as e:
            self.last_error = e
            log.error("Config %s rejected, keeping version %s: %s %s", self.path, self.version, e, e.details or "")
            return False
        self.config, self.text, self.version, self.last_error = cfg, text, version, None
        self._effective_cache.clear()
        log.info("Config loaded, version %s", version)
        return True

    def save_text(self, text: str) -> MonitoringConfig:
        """Validate and atomically write new config text, keeping a .bak copy."""
        cfg, _ = parse_config_text(text)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            bak = self.path.with_suffix(self.path.suffix + ".bak")
            bak.write_text(self.path.read_text(encoding="utf-8"), encoding="utf-8")
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".monitoring-", suffix=".yaml")
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(tmp, self.path)
        self.load()
        return cfg

    # ---- effective config --------------------------------------------------
    def effective(self, department: str | None = None, employee_crm_id: str | None = None) -> MonitoringConfig:
        key = (department, employee_crm_id)
        cached = self._effective_cache.get(key)
        if cached is not None:
            return cached
        cfg = self.config
        dep_ov = cfg.overrides.departments.get(department or "", None)
        emp_ov = cfg.overrides.employees.get(employee_crm_id or "", None)
        if dep_ov or emp_ov:
            merged = cfg.model_dump(exclude={"overrides"})
            if dep_ov:
                merged = deep_merge(merged, dep_ov)
            if emp_ov:
                merged = deep_merge(merged, emp_ov)
            cfg = MonitoringConfig.model_validate(merged)
        self._effective_cache[key] = cfg
        return cfg

    # ---- watching ----------------------------------------------------------
    def on_change(self, listener: Listener) -> None:
        if listener not in self._listeners:
            self._listeners.append(listener)

    async def _notify(self) -> None:
        for listener in self._listeners:
            try:
                await listener(self)
            except Exception:  # noqa: BLE001
                log.exception("Config listener failed")

    async def save_and_notify(self, text: str) -> MonitoringConfig:
        old_version = self.version
        cfg = self.save_text(text)
        if self.version != old_version:
            await self._notify()
        return cfg

    async def check_for_changes(self) -> bool:
        try:
            mtime = self.path.stat().st_mtime
        except FileNotFoundError:
            return False
        if mtime == self._mtime:
            return False
        changed = self.load()
        if changed:
            await self._notify()
        return changed

    async def watch(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            await self.check_for_changes()


_runtime: RuntimeConfig | None = None


def get_runtime_config() -> RuntimeConfig:
    global _runtime
    if _runtime is None:
        from app.core.settings import get_settings

        _runtime = RuntimeConfig(get_settings().config_path)
        _runtime.load()
    return _runtime


def set_runtime_config(rc: RuntimeConfig | None) -> None:
    """Used by tests."""
    global _runtime
    _runtime = rc
