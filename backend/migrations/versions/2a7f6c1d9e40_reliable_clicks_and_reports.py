"""add idempotent click events and asynchronous reports

Revision ID: 2a7f6c1d9e40
Revises: a47c91d5e802
Create Date: 2026-12-21 00:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "2a7f6c1d9e40"
down_revision: Union[str, Sequence[str], None] = "a47c91d5e802"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "event_id" not in {
        column["name"] for column in inspector.get_columns("clicks")
    }:
        op.add_column(
            "clicks",
            sa.Column("event_id", sa.String(length=36), nullable=True),
        )
        clicks = sa.table(
            "clicks",
            sa.column("click_id", sa.Integer()),
            sa.column("event_id", sa.String(length=36)),
        )
        for (click_id,) in bind.execute(sa.select(clicks.c.click_id)):
            bind.execute(
                clicks.update()
                .where(clicks.c.click_id == click_id)
                .values(event_id=f"legacy-{click_id}")
            )
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("clicks") as batch_op:
                batch_op.alter_column(
                    "event_id",
                    existing_type=sa.String(length=36),
                    nullable=False,
                )
        else:
            op.alter_column(
                "clicks",
                "event_id",
                existing_type=sa.String(length=36),
                nullable=False,
            )

    constraints = sa.inspect(bind).get_unique_constraints("clicks")
    indexes = sa.inspect(bind).get_indexes("clicks")
    if not any(
        constraint.get("name") == "uq_clicks_event_id"
        for constraint in constraints
    ) and not any(index.get("name") == "uq_clicks_event_id" for index in indexes):
        if bind.dialect.name == "sqlite":
            op.create_index(
                "uq_clicks_event_id",
                "clicks",
                ["event_id"],
                unique=True,
            )
        else:
            op.create_unique_constraint(
                "uq_clicks_event_id",
                "clicks",
                ["event_id"],
            )

    if not inspector.has_table("reports"):
        op.create_table(
            "reports",
            sa.Column("report_id", sa.String(length=36), primary_key=True),
            sa.Column(
                "workspace_id",
                sa.Integer(),
                sa.ForeignKey("workspaces.workspace_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "requested_by_user_id",
                sa.Integer(),
                sa.ForeignKey("users.user_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("days", sa.Integer(), nullable=False),
            sa.Column(
                "status",
                sa.String(length=20),
                nullable=False,
                server_default="queued",
            ),
            sa.Column("content", sa.Text(), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "expires_at",
                sa.DateTime(timezone=True),
                nullable=False,
            ),
            sa.CheckConstraint(
                "status IN ('queued', 'running', 'ready', 'failed')",
                name="ck_reports_status",
            ),
            sa.CheckConstraint("days IN (7, 30, 90)", name="ck_reports_days"),
        )
        op.create_index("ix_reports_workspace_id", "reports", ["workspace_id"])
        op.create_index(
            "ix_reports_requested_by_user_id",
            "reports",
            ["requested_by_user_id"],
        )

    if bind.dialect.name == "postgresql":
        op.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE ON reports TO snip_app"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("reports"):
        op.drop_index("ix_reports_requested_by_user_id", table_name="reports")
        op.drop_index("ix_reports_workspace_id", table_name="reports")
        op.drop_table("reports")
    constraints = inspector.get_unique_constraints("clicks")
    indexes = inspector.get_indexes("clicks")
    if any(
        constraint.get("name") == "uq_clicks_event_id" for constraint in constraints
    ):
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("clicks") as batch_op:
                batch_op.drop_constraint("uq_clicks_event_id", type_="unique")
        else:
            op.drop_constraint("uq_clicks_event_id", "clicks", type_="unique")
    elif any(index.get("name") == "uq_clicks_event_id" for index in indexes):
        op.drop_index("uq_clicks_event_id", table_name="clicks")
    if "event_id" in {
        column["name"] for column in inspector.get_columns("clicks")
    }:
        if bind.dialect.name == "sqlite":
            with op.batch_alter_table("clicks") as batch_op:
                batch_op.drop_column("event_id")
        else:
            op.drop_column("clicks", "event_id")
