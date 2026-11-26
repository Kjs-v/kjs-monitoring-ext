"""Encrypted screenshot storage on the server disk."""

from __future__ import annotations

import io
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.runtime_config import get_runtime_config
from app.core.security import decrypt_bytes, encrypt_bytes
from app.core.settings import get_settings
from app.models import Device, Employee, Screenshot
from app.services.attendance import working_intervals

THUMB_WIDTH = 320


class ScreenshotRejected(Exception):
    pass


def _encode(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


async def store_screenshot(
    db: AsyncSession, device: Device, taken_at: datetime, monitor_count: int, data: bytes
) -> Screenshot | None:
    """Returns None (and stores nothing) if taken outside working time."""
    s = get_settings()
    if len(data) > s.max_screenshot_bytes:
        raise ScreenshotRejected("file too large")
    emp = await db.get(Employee, device.employee_id)
    assert emp is not None
    cfg = get_runtime_config().effective(emp.department, emp.crm_employee_id)
    if not (cfg.tracking.enabled and cfg.tracking.screenshot_enabled):
        return None
    intervals = await working_intervals(db, emp, taken_at, taken_at + timedelta(seconds=1))
    if not any(iv.contains(taken_at) for iv in intervals):
        return None

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except (UnidentifiedImageError, OSError) as e:
        raise ScreenshotRejected("not a valid image") from e
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    full = data if img.format == "WEBP" and img.width <= cfg.tracking.screenshot_max_width else None
    if full is None:
        if img.width > cfg.tracking.screenshot_max_width:
            ratio = cfg.tracking.screenshot_max_width / img.width
            img = img.resize((cfg.tracking.screenshot_max_width, max(1, int(img.height * ratio))))
        full = _encode(img, cfg.tracking.screenshot_quality)
    thumb_img = img.copy()
    thumb_img.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 4))
    thumb = _encode(thumb_img, 60)

    sid = uuid.uuid4()
    rel_dir = Path(taken_at.strftime("%Y/%m/%d")) / str(device.id)
    abs_dir = Path(s.screenshot_dir) / rel_dir
    abs_dir.mkdir(parents=True, exist_ok=True)
    full_rel, thumb_rel = rel_dir / f"{sid}.webp.enc", rel_dir / f"{sid}.thumb.webp.enc"
    (Path(s.screenshot_dir) / full_rel).write_bytes(encrypt_bytes(full))
    (Path(s.screenshot_dir) / thumb_rel).write_bytes(encrypt_bytes(thumb))

    shot = Screenshot(
        id=sid,
        device_id=device.id,
        taken_at=taken_at,
        storage_path=full_rel.as_posix(),
        thumb_path=thumb_rel.as_posix(),
        monitor_count=max(1, min(monitor_count, 16)),
        size_kb=max(1, len(full) // 1024),
    )
    db.add(shot)
    if device.last_screenshot_at is None or taken_at > device.last_screenshot_at:
        device.last_screenshot_at = taken_at
    await db.commit()
    return shot


def read_screenshot(shot: Screenshot, thumb: bool = False) -> bytes:
    rel = shot.thumb_path if thumb else shot.storage_path
    return decrypt_bytes((Path(get_settings().screenshot_dir) / rel).read_bytes())
