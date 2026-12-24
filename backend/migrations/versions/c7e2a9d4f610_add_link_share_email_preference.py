"""add per-user email preference for shared links

Revision ID: c7e2a9d4f610
Revises: a9d5e3c7b210
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c7e2a9d4f610"
down_revision: Union[str, Sequence[str], None] = "a9d5e3c7b210"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column(
            "link_share_email_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "link_share_email_enabled")
