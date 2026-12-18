"""add click tracking

Revision ID: f6a19d2c4e81
Revises: 8d2a4f6c1b90
Create Date: 2026-12-16 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "f6a19d2c4e81"
down_revision: Union[str, Sequence[str], None] = "8d2a4f6c1b90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table("clicks"):
        op.create_table(
            "clicks",
            sa.Column("click_id", sa.Integer(), primary_key=True),
            sa.Column(
                "link_id",
                sa.Integer(),
                sa.ForeignKey("links.link_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("ip_address", sa.String(45), nullable=False),
            sa.Column("user_agent", sa.Text(), nullable=True),
            sa.Column(
                "clicked_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        inspector = sa.inspect(op.get_bind())
    if "ix_clicks_link_id" not in {
        index["name"] for index in inspector.get_indexes("clicks")
    }:
        op.create_index("ix_clicks_link_id", "clicks", ["link_id"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON clicks TO snip_app")
        op.execute("GRANT USAGE, SELECT ON SEQUENCE clicks_click_id_seq TO snip_app")


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("clicks"):
        if "ix_clicks_link_id" in {
            index["name"] for index in inspector.get_indexes("clicks")
        }:
            op.drop_index("ix_clicks_link_id", table_name="clicks")
        op.drop_table("clicks")
