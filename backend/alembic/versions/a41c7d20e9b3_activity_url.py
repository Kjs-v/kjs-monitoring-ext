"""activity_events.url (page link, only with tracking.record_links)

Revision ID: a41c7d20e9b3
Revises: 8065196ef7be
Create Date: 2026-12-01 12:30:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a41c7d20e9b3"
down_revision: Union[str, Sequence[str], None] = "8065196ef7be"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("activity_events", sa.Column("url", sa.String(length=1000), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("activity_events") as batch_op:
        batch_op.drop_column("url")
