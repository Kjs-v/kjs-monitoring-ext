"""lock_events.message: the admin's own text for a lock made by hand (kind "admin")

Revision ID: a9c4e7d2f1b6
Revises: a7b3d9e1c5f2
Create Date: 2026-12-28 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9c4e7d2f1b6"
down_revision: str | Sequence[str] | None = "a7b3d9e1c5f2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("lock_events", sa.Column("message", sa.String(length=300), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("lock_events") as batch_op:
        batch_op.drop_column("message")
