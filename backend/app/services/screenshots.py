"""Encrypted screenshot storage on the server disk."""

from __future__ import annotations

import asyncio
import io
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.runtime_config import get_runtime_config
from app.core.security import decrypt_bytes, encrypt_bytes
from app.core.settings import get_settings
from app.models import Device, Employee, Screenshot
from app.services.attendance import working_intervals

THUMB_WIDTH = 320
# A few KB of compressed data can declare a picture that takes gigabytes to decode: refused from the header, before
# load(). 50 M pixels is well above 8K (33 M); Pillow refuses past this as well (DecompressionBombError at 2x).
MAX_PIXELS = 50_000_000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS


class ScreenshotRejected(Exception):
    pass


_image_slots = asyncio.Semaphore(2)


def _process_and_write(data: bytes, max_width: int, quality: int, root: Path, full_rel: Path, thumb_rel: Path) -> int:
    """Validate, downscale, encode full image + thumbnail, encrypt and write both. Returns the full image size."""
    try:
        img = Image.open(io.BytesIO(data))
        if img.width * img.height > MAX_PIXELS:
            raise ScreenshotRejected("image too large")
        img.load()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as e:
        raise ScreenshotRejected("not a valid image") from e
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    full = data if img.format == "WEBP" and img.width <= max_width else None
    if full is None:
        if img.width > max_width:
            img = img.resize((max_width, max(1, int(img.height * max_width / img.width))))
        full = _encode(img, quality)
    thumb_img = img.copy()
    thumb_img.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 4))
    thumb = _encode(thumb_img, 60)
    (root / full_rel).parent.mkdir(parents=True, exist_ok=True)
    (root / full_rel).write_bytes(encrypt_bytes(full))
    (root / thumb_rel).write_bytes(encrypt_bytes(thumb))
    return len(full)


def _encode(img: Image.Image, quality: int) -> bytes:
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=4)
    return buf.getvalue()


async def store_screenshot(
    db: AsyncSession, device: Device, taken_at: datetime, monitor_count: int, data: bytes, monitor: int | None = None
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

    sent = select(Screenshot).where(
        Screenshot.device_id == device.id,
        Screenshot.taken_at == taken_at,
        Screenshot.monitor.is_(None) if monitor is None else Screenshot.monitor == monitor,
    )
    if (known := await db.scalar(sent.limit(1))) is not None:
        return known  # sent again: the answer to the first time got lost

    sid = uuid.uuid4()
    rel_dir = Path(taken_at.strftime("%Y/%m/%d")) / str(device.id)
    full_rel, thumb_rel = rel_dir / f"{sid}.webp.enc", rel_dir / f"{sid}.thumb.webp.enc"
    # Decode / resize / WebP-encode / encrypt is ~0.1-0.4 s of CPU per screenshot: run it in a thread (Pillow and
    # AES release the GIL) and at most a few at a time, so it never stalls other requests on this worker.
    async with _image_slots:
        full_len = await asyncio.to_thread(
            _process_and_write,
            data,
            cfg.tracking.screenshot_max_width,
            cfg.tracking.screenshot_quality,
            Path(s.screenshot_dir),
            full_rel,
            thumb_rel,
        )

    # Processing takes a while. Meanwhile the same picture may have come again, or a break that covers it: looked at
    # again with the device locked, so the other upload and purge_outside_working come first or after.
    await db.execute(select(Device.id).where(Device.id == device.id).with_for_update(key_share=True))
    known = await db.scalar(sent.limit(1))
    intervals = await working_intervals(db, emp, taken_at, taken_at + timedelta(seconds=1))
    if known is not None or not any(iv.contains(taken_at) for iv in intervals):
        for rel in (full_rel, thumb_rel):
            (Path(s.screenshot_dir) / rel).unlink(missing_ok=True)
        await db.commit()  # lets go of the lock
        return known

    shot = Screenshot(
        id=sid,
        device_id=device.id,
        taken_at=taken_at,
        storage_path=full_rel.as_posix(),
        thumb_path=thumb_rel.as_posix(),
        monitor_count=max(1, monitor or 1, min(monitor_count, 16)),
        monitor=monitor,
        size_kb=max(1, full_len // 1024),
    )
    db.add(shot)
    if device.last_screenshot_at is None or taken_at > device.last_screenshot_at:
        device.last_screenshot_at = taken_at
    await db.commit()
    return shot


def read_screenshot(shot: Screenshot, thumb: bool = False) -> bytes:
    rel = shot.thumb_path if thumb else shot.storage_path
    return decrypt_bytes((Path(get_settings().screenshot_dir) / rel).read_bytes())
