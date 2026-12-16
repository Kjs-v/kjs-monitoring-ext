"""daily_summaries.meeting_min: meeting time (also counted as worked and productive)

Revision ID: a7b3d9e1c5f2
Revises: f6a1c3e8b2d4
Create Date: 2026-12-15 21:00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "a7b3d9e1c5f2"
down_revision: Union[str, Sequence[str], None] = "f6a1c3e8b2d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("daily_summaries", sa.Column("meeting_min", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("daily_summaries") as batch_op:
        batch_op.drop_column("meeting_min")
