"""store requested report link expiry duration

Revision ID: a9d5e3c7b210
Revises: 7e4c9a1b2d60
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a9d5e3c7b210"
down_revision: Union[str, Sequence[str], None] = "7e4c9a1b2d60"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column(
            "expiry_seconds",
            sa.Integer(),
            nullable=False,
            server_default="604800",
        ),
    )


def downgrade() -> None:
    op.drop_column("reports", "expiry_seconds")
