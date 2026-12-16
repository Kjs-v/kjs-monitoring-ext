"""lock_events.kind: closed, idle or idle_daily (idle added up over the day)

Revision ID: f6a1c3e8b2d4
Revises: e5f9b2c7d1a3
Create Date: 2026-12-15 13:00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "f6a1c3e8b2d4"
down_revision: Union[str, Sequence[str], None] = "e5f9b2c7d1a3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Locks from before stay empty: which rule made them is not known.
    op.add_column("lock_events", sa.Column("kind", sa.String(length=20), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("lock_events") as batch_op:
        batch_op.drop_column("kind")
