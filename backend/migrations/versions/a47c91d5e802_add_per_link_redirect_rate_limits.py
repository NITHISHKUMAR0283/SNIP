"""add per-link redirect rate limit settings

Revision ID: a47c91d5e802
Revises: d4a9c2e6f183
Create Date: 2026-12-18 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "a47c91d5e802"
down_revision: Union[str, Sequence[str], None] = "d4a9c2e6f183"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("links") as batch_op:
        batch_op.add_column(
            sa.Column(
                "rate_limit_requests",
                sa.Integer(),
                server_default=sa.text("300"),
                nullable=False,
            )
        )
        batch_op.add_column(
            sa.Column(
                "rate_limit_window_seconds",
                sa.Integer(),
                server_default=sa.text("60"),
                nullable=False,
            )
        )
        batch_op.create_check_constraint(
            "ck_links_rate_limit_requests",
            "rate_limit_requests BETWEEN 1 AND 1000000",
        )
        batch_op.create_check_constraint(
            "ck_links_rate_limit_window_seconds",
            "rate_limit_window_seconds BETWEEN 1 AND 86400",
        )


def downgrade() -> None:
    with op.batch_alter_table("links") as batch_op:
        batch_op.drop_constraint("ck_links_rate_limit_window_seconds", type_="check")
        batch_op.drop_constraint("ck_links_rate_limit_requests", type_="check")
        batch_op.drop_column("rate_limit_window_seconds")
        batch_op.drop_column("rate_limit_requests")
