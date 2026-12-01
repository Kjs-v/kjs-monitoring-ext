"""open_items: every open window, tab and program (tracking.open_items_enabled)

Revision ID: b7d2f4a91c08
Revises: a41c7d20e9b3
Create Date: 2026-12-01 20:00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

import app.core.db

revision: str = "b7d2f4a91c08"
down_revision: Union[str, Sequence[str], None] = "a41c7d20e9b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "open_items",
        sa.Column("id", app.core.db.BigIntPK, primary_key=True),
        sa.Column("device_id", app.core.db.BigIntPK, sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("kind", sa.String(length=10), nullable=False),
        sa.Column("app_name", sa.String(length=200), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("domain", sa.String(length=255), nullable=True),
        sa.Column("url", sa.String(length=1000), nullable=True),
        sa.Column("system", sa.Boolean(), nullable=False),
        sa.Column("sound_sec", sa.Integer(), nullable=False),
        sa.Column("started_at", app.core.db.UTCDateTime(), nullable=False),
        sa.Column("ended_at", app.core.db.UTCDateTime(), nullable=False),
        sa.UniqueConstraint("device_id", "key", "started_at", name="uq_open_items_device_key_start"),
    )
    op.create_index("ix_open_items_device_started", "open_items", ["device_id", "started_at"])
    op.create_index("ix_open_items_ended", "open_items", ["ended_at"])


def downgrade() -> None:
    op.drop_table("open_items")
