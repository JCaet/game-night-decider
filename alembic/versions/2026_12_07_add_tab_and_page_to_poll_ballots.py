"""add tab and page to poll_ballots

Revision ID: f1c6a08d72b5
Revises: e7b3d1a96c40
Create Date: 2026-12-07 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f1c6a08d72b5"
down_revision: str | Sequence[str] | None = "e7b3d1a96c40"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Remember what each button ballot is showing."""
    with op.batch_alter_table("poll_ballots", schema=None) as batch_op:
        batch_op.add_column(sa.Column("tab", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("page", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    """Forget what each button ballot is showing."""
    with op.batch_alter_table("poll_ballots", schema=None) as batch_op:
        batch_op.drop_column("page")
        batch_op.drop_column("tab")
