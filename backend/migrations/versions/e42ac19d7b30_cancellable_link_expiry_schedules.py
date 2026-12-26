"""store cancellable link expiry schedules in the database

Revision ID: e42ac19d7b30
Revises: c7e2a9d4f610
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "e42ac19d7b30"
down_revision: Union[str, Sequence[str], None] = "c7e2a9d4f610"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("link_expiry_schedules"):
        op.create_table(
            "link_expiry_schedules",
            sa.Column(
                "link_id",
                sa.Integer(),
                sa.ForeignKey("links.link_id", ondelete="CASCADE"),
                primary_key=True,
            ),
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("scheduled_for", sa.DateTime(timezone=True), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
        )
        inspector = sa.inspect(bind)
    else:
        columns = {column["name"] for column in inspector.get_columns("link_expiry_schedules")}
        required = {"link_id", "deleted_at", "scheduled_for", "created_at"}
        if not required.issubset(columns):
            raise RuntimeError(
                "link_expiry_schedules already exists but does not have the "
                "expected columns; inspect the table before migrating"
            )

    indexes = {index["name"] for index in inspector.get_indexes("link_expiry_schedules")}
    if "ix_link_expiry_schedules_due" not in indexes:
        op.create_index(
            "ix_link_expiry_schedules_due",
            "link_expiry_schedules",
            ["scheduled_for"],
        )
    if bind.dialect.name == "postgresql":
        op.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE "
            "ON link_expiry_schedules TO snip_app"
        )


def downgrade() -> None:
    op.drop_index(
        "ix_link_expiry_schedules_due",
        table_name="link_expiry_schedules",
    )
    op.drop_table("link_expiry_schedules")
