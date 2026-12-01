"""screenshots.monitor (tracking.screenshot_per_monitor)

Revision ID: c93e5d10ab47
Revises: b7d2f4a91c08
Create Date: 2026-12-01 21:00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "c93e5d10ab47"
down_revision: Union[str, Sequence[str], None] = "b7d2f4a91c08"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("screenshots", sa.Column("monitor", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("screenshots") as batch_op:
        batch_op.drop_column("monitor")
