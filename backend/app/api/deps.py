from collections.abc import Callable

import jwt
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import constant_eq, decode_jwt, hash_token
from app.core.settings import get_settings
from app.models import AdminUser, Device, Employee, Role

DB = Depends(get_session)


async def get_device(authorization: str | None = Header(default=None), db: AsyncSession = DB) -> Device:
    if not authorization or not authorization.startswith("Device "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing device token")
    return await device_from_token(db, authorization.removeprefix("Device ").strip())


async def device_from_token(db: AsyncSession, token: str) -> Device:
    device = await db.scalar(select(Device).where(Device.device_token_hash == hash_token(token)))
    if device is None or device.revoked_at is not None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid or revoked device")
    return device


async def get_admin(authorization: str | None = Header(default=None), db: AsyncSession = DB) -> AdminUser:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        claims = decode_jwt(authorization[7:].strip())
    except jwt.PyJWTError as e:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from e
    if claims.get("typ") != "admin":
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token type")
    admin = await db.get(AdminUser, int(claims["sub"]))
    if admin is None or not admin.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "inactive user")
    return admin


def require_roles(*roles: Role) -> Callable:
    async def dep(admin: AdminUser = Depends(get_admin)) -> AdminUser:
        if admin.role not in roles:
            raise HTTPException(status.HTTP_403_FORBIDDEN, "not allowed for your role")
        return admin

    return dep


FULL_ACCESS = (Role.OWNER, Role.HR, Role.IT)


async def visible_employee_ids(db: AsyncSession, admin: AdminUser) -> set[int] | None:
    """None = all employees. Managers see their own team (direct reports and backup duties)."""
    if admin.role in FULL_ACCESS:
        return None
    if admin.employee_id is None:
        return set()
    rows = await db.scalars(
        select(Employee.id).where(or_(Employee.manager_id == admin.employee_id, Employee.backup_approver_id == admin.employee_id))
    )
    return set(rows.all())


async def ensure_can_see(db: AsyncSession, admin: AdminUser, employee_id: int) -> None:
    ids = await visible_employee_ids(db, admin)
    if ids is not None and employee_id not in ids:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "employee not in your team")


async def require_crm(x_api_key: str | None = Header(default=None)) -> None:
    if not x_api_key or not constant_eq(x_api_key, get_settings().crm_inbound_api_key):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid CRM API key")


async def crm_actor(x_actor: str | None = Header(default=None), db: AsyncSession = DB) -> Employee | None:
    if not x_actor:
        return None
    return await db.scalar(select(Employee).where(Employee.crm_employee_id == x_actor))


def client_ip(request: Request) -> str | None:
    # Never read X-Forwarded-For here (any caller can send it). Behind nginx, uvicorn --proxy-headers
    # has already replaced request.client with the real address; the API port is not published.
    return request.client.host if request.client else None
