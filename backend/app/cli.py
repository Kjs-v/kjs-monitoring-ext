"""Admin command line.

python -m app.cli create-admin --email owner@company.com --name "Owner" --role owner
python -m app.cli init-db          # dev only (prod uses: alembic upgrade head)
python -m app.cli check-config     # validate config/monitoring.yaml
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy import select

from app.core.db import create_all, session_factory
from app.core.runtime_config import ConfigError, parse_config_text
from app.core.security import hash_password
from app.core.settings import get_settings
from app.models import AdminUser, Employee, Role


async def create_admin(email: str, name: str, role: str, password: str, crm_employee_id: str | None) -> None:
    async with session_factory()() as db:
        employee_id = None
        if crm_employee_id:
            emp = await db.scalar(select(Employee).where(Employee.crm_employee_id == crm_employee_id))
            if emp is None:
                sys.exit(f"Employee {crm_employee_id} not found (sync employees from the CRM first)")
            employee_id = emp.id
        existing = await db.scalar(select(AdminUser).where(AdminUser.email == email.lower()))
        if existing:
            existing.password_hash, existing.role, existing.name, existing.employee_id = (
                hash_password(password),
                role,
                name,
                employee_id,
            )
            print(f"Updated admin {email}")
        else:
            db.add(
                AdminUser(
                    email=email.lower(), name=name, role=role, password_hash=hash_password(password), employee_id=employee_id
                )
            )
            print(f"Created admin {email} ({role})")
        await db.commit()


def main() -> None:
    p = argparse.ArgumentParser(prog="app.cli")
    sub = p.add_subparsers(dest="cmd", required=True)
    ca = sub.add_parser("create-admin")
    ca.add_argument("--email", required=True)
    ca.add_argument("--name", required=True)
    ca.add_argument("--role", choices=[r.value for r in Role], default="owner")
    ca.add_argument("--crm-employee-id", help="link to an employee (required for managers and CRM SSO)")
    ca.add_argument("--password", help="omit to be prompted")
    sub.add_parser("init-db")
    sub.add_parser("check-config")
    a = p.parse_args()

    if a.cmd == "create-admin":
        pw = a.password or getpass.getpass("Password: ")
        if len(pw) < 10:
            sys.exit("Password must be at least 10 characters")
        asyncio.run(create_admin(a.email, a.name, a.role, pw, a.crm_employee_id))
    elif a.cmd == "init-db":
        asyncio.run(create_all())
        print("Tables created")
    elif a.cmd == "check-config":
        path = get_settings().config_path
        try:
            parse_config_text(path.read_text(encoding="utf-8"))
        except ConfigError as e:
            print(f"INVALID: {e}\n{e.details or ''}")
            sys.exit(1)
        print(f"OK: {path}")


if __name__ == "__main__":
    main()
