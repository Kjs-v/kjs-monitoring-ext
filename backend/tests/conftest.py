import os
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

# ---- environment must be set before the app is imported ----------------------
_TMP = Path(tempfile.mkdtemp(prefix="montest-"))
_SRC_CONFIG = Path(__file__).resolve().parents[1] / "config" / "monitoring.yaml"
os.environ.update(
    ENV="test",
    DATABASE_URL=f"sqlite+aiosqlite:///{(_TMP / 'test.db').as_posix()}",
    SCREENSHOT_DIR=str(_TMP / "shots"),
    CONFIG_PATH=str(_TMP / "monitoring.yaml"),
    CRM_MODE="fake",
    CRM_INBOUND_API_KEY="test-crm-key",
)

import httpx  # noqa: E402
from sqlalchemy import event, select  # noqa: E402

from app.core import db as dbmod  # noqa: E402
from app.core.db import Base  # noqa: E402
from app.core.runtime_config import get_runtime_config, set_runtime_config  # noqa: E402
from app.core.security import hash_password  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models import AdminUser, Employee  # noqa: E402
from app.services.crm_client import FakeCrmClient, set_crm_client  # noqa: E402
from app.services.realtime import hub  # noqa: E402

CRM_HEADERS = {"X-Api-Key": "test-crm-key"}


def now() -> datetime:
    return datetime.now(UTC)


def ago(minutes: float) -> datetime:
    return now() - timedelta(minutes=minutes)


@pytest.fixture
def config_path() -> Path:
    path = Path(os.environ["CONFIG_PATH"])
    shutil.copy(_SRC_CONFIG, path)
    set_runtime_config(None)
    return path


class NulRefused(Exception):
    """What Postgres does with a NUL in text ("invalid byte sequence for encoding UTF8: 0x00")."""


def _has_nul(value) -> bool:
    if isinstance(value, str):
        return "\x00" in value
    if isinstance(value, dict):
        return any(_has_nul(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_nul(v) for v in value)
    return False


def _refuse_nul(conn, cursor, statement, parameters, context, executemany):
    """SQLite stores a NUL, Postgres (production) refuses it: the tests refuse it too, so a NUL that reaches
    the database fails here as it would on the server, instead of passing quietly."""
    if _has_nul(parameters):
        raise NulRefused("Postgres has no NUL in text")


@pytest.fixture
async def app_client(config_path):
    dbmod.init_engine(os.environ["DATABASE_URL"])
    event.listen(dbmod.get_engine().sync_engine, "before_cursor_execute", _refuse_nul)
    async with dbmod.get_engine().begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    fake = FakeCrmClient()
    set_crm_client(fake)
    get_runtime_config()
    hub._conns.clear()
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        client.fake_crm = fake  # type: ignore[attr-defined]
        yield client
    await dbmod.get_engine().dispose()


@pytest.fixture
async def db():
    async with dbmod.session_factory()() as session:
        yield session


async def seed_people(client) -> None:
    r = await client.post(
        "/api/dev/crm/employees",
        json=[
            {"employee_id": "MGR-1", "name": "Manager One", "department": "Engineering"},
            {"employee_id": "HR-1", "name": "Backup Approver", "department": "HR"},
            {
                "employee_id": "EMP-1",
                "name": "Asha",
                "department": "Engineering",
                "manager_id": "MGR-1",
                "backup_approver_id": "HR-1",
            },
            {"employee_id": "EMP-2", "name": "Ravi", "department": "Marketing", "manager_id": "MGR-1"},
            {"employee_id": "EMP-3", "name": "Other Team", "department": "Sales"},
        ],
    )
    assert r.status_code == 200, r.text


async def make_admin(client, role="owner", email="owner@test.local", crm_employee_id: str | None = None) -> dict:
    async with dbmod.session_factory()() as session:
        emp_id = None
        if crm_employee_id:
            emp_id = (await session.scalar(select(Employee).where(Employee.crm_employee_id == crm_employee_id))).id
        session.add(
            AdminUser(
                email=email, name=role.title(), role=role, password_hash=hash_password("correct-horse-1"), employee_id=emp_id
            )
        )
        await session.commit()
    r = await client.post("/api/admin/auth/login", json={"email": email, "password": "correct-horse-1"})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


async def enroll(client, admin_headers, crm_id="EMP-1", hostname="LAPTOP-1") -> tuple[dict, dict]:
    r = await client.post("/api/admin/enroll-tokens", json={"crm_employee_id": crm_id}, headers=admin_headers)
    assert r.status_code == 200, r.text
    r = await client.post("/api/agent/register", json={"enroll_token": r.json()["enroll_token"], "hostname": hostname})
    assert r.status_code == 200, r.text
    body = r.json()
    return {"Authorization": f"Device {body['device_token']}"}, body


async def crm_event(client, crm_id: str, event: str, at: datetime | None = None, break_type: str | None = None):
    payload = {"employee_id": crm_id, "event": event, "break_type": break_type}
    if at:
        payload["at"] = at.isoformat()
    r = await client.post("/api/dev/crm/events", json=payload)
    assert r.status_code == 200, r.text


@pytest.fixture
def check_out_unlocks(app_client, monkeypatch):
    """The shipped config is admin-only (lock.release_on_punch_out: false); this switches the other choice on."""
    from app.core.runtime_config import get_runtime_config

    monkeypatch.setattr(get_runtime_config().config.lock, "release_on_punch_out", True)
    get_runtime_config()._effective_cache.clear()
