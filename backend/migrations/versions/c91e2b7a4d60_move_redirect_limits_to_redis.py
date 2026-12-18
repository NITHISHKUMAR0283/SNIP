"""remove the PostgreSQL redirect counter table; Redis now holds counters

Revision ID: c91e2b7a4d60
Revises: f6a19d2c4e81
Create Date: 2026-12-16 00:00:01.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "c91e2b7a4d60"
down_revision: Union[str, Sequence[str], None] = "f6a19d2c4e81"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("rate_limits"):
        op.drop_table("rate_limits")


def downgrade() -> None:
    op.create_table(
        "rate_limits",
        sa.Column("rate_limit_id", sa.Integer(), primary_key=True),
        sa.Column("client_ip", sa.String(45), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.UniqueConstraint("client_ip", "window_start", name="uq_rate_limit_ip_window"),
    )
