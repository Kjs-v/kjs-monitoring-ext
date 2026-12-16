"""enroll_tokens.expires_at may be empty: an enrollment link that never expires

Revision ID: e5f9b2c7d1a3
Revises: d4e8a1f6b2c9
Create Date: 2026-12-15 12:00:00

"""

from typing import Sequence, Union

from alembic import op
import app.core.db

revision: str = "e5f9b2c7d1a3"
down_revision: Union[str, Sequence[str], None] = "d4e8a1f6b2c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("enroll_tokens") as batch_op:
        batch_op.alter_column("expires_at", existing_type=app.core.db.UTCDateTime(timezone=True), nullable=True)


def downgrade() -> None:
    # A link that never expires gets the old longest life, 30 days from now.
    op.execute("UPDATE enroll_tokens SET expires_at = CURRENT_TIMESTAMP + INTERVAL '30 days' WHERE expires_at IS NULL")
    with op.batch_alter_table("enroll_tokens") as batch_op:
        batch_op.alter_column("expires_at", existing_type=app.core.db.UTCDateTime(timezone=True), nullable=False)
