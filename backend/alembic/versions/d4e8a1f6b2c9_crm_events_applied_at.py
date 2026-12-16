"""crm_events.applied_at: events for a person not known yet are kept and applied later (O17)

Revision ID: d4e8a1f6b2c9
Revises: c93e5d10ab47
Create Date: 2026-12-11 12:00:00

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
import app.core.db

revision: str = "d4e8a1f6b2c9"
down_revision: Union[str, Sequence[str], None] = "c93e5d10ab47"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PENDING = sa.text("applied_at IS NULL")


def upgrade() -> None:
    op.add_column("crm_events", sa.Column("applied_at", app.core.db.UTCDateTime(timezone=True), nullable=True))
    # Until now only events of known people were stored, and each was applied when stored.
    op.execute("UPDATE crm_events SET applied_at = received_at")
    op.create_index(
        "ix_crm_events_pending", "crm_events", ["crm_employee_id"], postgresql_where=PENDING, sqlite_where=PENDING
    )


def downgrade() -> None:
    op.drop_index("ix_crm_events_pending", table_name="crm_events")
    # Events still waiting for their person were never applied: gone, as before this revision.
    op.execute("DELETE FROM crm_events WHERE applied_at IS NULL")
    with op.batch_alter_table("crm_events") as batch_op:
        batch_op.drop_column("applied_at")
