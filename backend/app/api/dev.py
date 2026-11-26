"""Development-only endpoints to drive the fake CRM (enabled when ENV=dev and CRM_MODE=fake).

Lets you test laptops before the real CRM integration exists:
    POST /api/dev/crm/employees  -> add employees to the fake CRM and sync them
    POST /api/dev/crm/events     -> punch in / break / punch out, then poll immediately
"""

from datetime import datetime

from fastapi import APIRouter
from pydantic import AwareDatetime, BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import DB
from app.core.db import utcnow
from app.services.crm_client import CrmEmployee, EventType, FakeCrmClient, get_crm_client
from app.services.crm_sync import poll_attendance, sync_employees

router = APIRouter(prefix="/api/dev/crm", tags=["dev"])


class DevEmployee(BaseModel):
    employee_id: str
    name: str
    email: str | None = None
    department: str | None = None
    manager_id: str | None = None
    backup_approver_id: str | None = None


class DevEvent(BaseModel):
    employee_id: str
    event: EventType
    at: AwareDatetime | None = None
    break_type: str | None = None


def _fake() -> FakeCrmClient:
    client = get_crm_client()
    assert isinstance(client, FakeCrmClient)
    return client


@router.post("/employees")
async def add_employees(people: list[DevEmployee], db: AsyncSession = DB):
    fake = _fake()
    known = {p.employee_id: i for i, p in enumerate(fake.people)}
    for p in people:
        emp = CrmEmployee(**p.model_dump())
        if p.employee_id in known:
            fake.people[known[p.employee_id]] = emp
        else:
            fake.people.append(emp)
    return {"synced": await sync_employees(db, fake)}


@router.post("/events")
async def add_event(ev: DevEvent, db: AsyncSession = DB):
    fake = _fake()
    at: datetime = ev.at or utcnow()
    ch = fake.add(ev.employee_id, ev.event, at, ev.break_type)
    await poll_attendance(db, fake)
    return {"id": ch.id, "at": at}
