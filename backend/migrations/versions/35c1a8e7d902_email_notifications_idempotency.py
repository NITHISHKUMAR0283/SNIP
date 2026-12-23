"""add notification/email delivery and link idempotency

Revision ID: 35c1a8e7d902
Revises: 2a7f6c1d9e40
Create Date: 2026-12-21 00:01:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "35c1a8e7d902"
down_revision: Union[str, Sequence[str], None] = "2a7f6c1d9e40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_column_if_missing(table_name: str, column: sa.Column) -> None:
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table_name)}
    if column.name not in columns:
        op.add_column(table_name, column)


def _create_unique_if_missing(
    table_name: str,
    constraint_name: str,
    column_names: list[str],
) -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if any(
        constraint.get("name") == constraint_name
        for constraint in inspector.get_unique_constraints(table_name)
    ) or any(
        index.get("name") == constraint_name
        for index in inspector.get_indexes(table_name)
    ):
        return
    if bind.dialect.name == "sqlite":
        op.create_index(
            constraint_name,
            table_name,
            column_names,
            unique=True,
        )
    else:
        op.create_unique_constraint(constraint_name, table_name, column_names)


def upgrade() -> None:
    _add_column_if_missing(
        "links",
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
    )
    _add_column_if_missing(
        "links",
        sa.Column("idempotency_hash", sa.String(length=64), nullable=True),
    )
    _add_column_if_missing(
        "link_shares",
        sa.Column("event_id", sa.String(length=36), nullable=True),
    )
    _add_column_if_missing(
        "link_activity",
        sa.Column("event_id", sa.String(length=36), nullable=True),
    )
    _create_unique_if_missing(
        "links",
        "uq_links_created_by_idempotency_key",
        ["created_by_user_id", "idempotency_key"],
    )
    _create_unique_if_missing(
        "link_shares",
        "uq_link_shares_event_id",
        ["event_id"],
    )
    _create_unique_if_missing(
        "link_activity",
        "uq_link_activity_event_id",
        ["event_id"],
    )

    bind = op.get_bind()
    if not sa.inspect(bind).has_table("notifications"):
        op.create_table(
            "notifications",
            sa.Column("notification_id", sa.Integer(), primary_key=True),
            sa.Column("event_id", sa.String(length=36), nullable=False),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("users.user_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "link_id",
                sa.Integer(),
                sa.ForeignKey("links.link_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("message", sa.String(length=255), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index("ix_notifications_user_id", "notifications", ["user_id"])
        op.create_index("ix_notifications_link_id", "notifications", ["link_id"])
    _create_unique_if_missing(
        "notifications",
        "uq_notifications_event_id",
        ["event_id"],
    )

    if not sa.inspect(bind).has_table("email_jobs"):
        op.create_table(
            "email_jobs",
            sa.Column("job_id", sa.String(length=36), primary_key=True),
            sa.Column("dedupe_key", sa.String(length=255), nullable=True),
            sa.Column("recipient", sa.String(length=255), nullable=False),
            sa.Column("subject", sa.String(length=255), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column(
                "priority",
                sa.Integer(),
                nullable=False,
                server_default="5",
            ),
            sa.Column(
                "status",
                sa.String(length=20),
                nullable=False,
                server_default="queued",
            ),
            sa.Column(
                "attempt_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
            sa.Column(
                "retry_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
            sa.Column("last_error", sa.Text(), nullable=True),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column(
                "updated_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint(
                "status IN ('queued', 'sending', 'retrying', 'failed', 'sent')",
                name="ck_email_jobs_status",
            ),
            sa.CheckConstraint(
                "priority BETWEEN 0 AND 10",
                name="ck_email_jobs_priority",
            ),
        )
    _add_column_if_missing(
        "email_jobs",
        sa.Column(
            "retry_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )
    _create_unique_if_missing(
        "email_jobs",
        "uq_email_jobs_dedupe_key",
        ["dedupe_key"],
    )

    if not sa.inspect(bind).has_table("email_log"):
        op.create_table(
            "email_log",
            sa.Column("log_id", sa.Integer(), primary_key=True),
            sa.Column(
                "job_id",
                sa.String(length=36),
                sa.ForeignKey("email_jobs.job_id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("attempt_number", sa.Integer(), nullable=False),
            sa.Column(
                "attempted_at",
                sa.DateTime(timezone=True),
                server_default=sa.func.now(),
                nullable=False,
            ),
            sa.Column("succeeded", sa.Boolean(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
            sa.UniqueConstraint(
                "job_id",
                "attempt_number",
                name="uq_email_log_job_attempt",
            ),
        )
        op.create_index("ix_email_log_job_id", "email_log", ["job_id"])

    if bind.dialect.name == "postgresql":
        op.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE "
            "ON notifications, email_jobs, email_log TO snip_app"
        )
        op.execute(
            "GRANT USAGE, SELECT ON SEQUENCE "
            "notifications_notification_id_seq, email_log_log_id_seq TO snip_app"
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("email_log"):
        op.drop_index("ix_email_log_job_id", table_name="email_log")
        op.drop_table("email_log")
    if inspector.has_table("email_jobs"):
        op.drop_table("email_jobs")
    if inspector.has_table("notifications"):
        op.drop_index("ix_notifications_link_id", table_name="notifications")
        op.drop_index("ix_notifications_user_id", table_name="notifications")
        op.drop_table("notifications")

    for table_name, constraint_name, columns in (
        ("link_activity", "uq_link_activity_event_id", ["event_id"]),
        ("link_shares", "uq_link_shares_event_id", ["event_id"]),
        (
            "links",
            "uq_links_created_by_idempotency_key",
            ["created_by_user_id", "idempotency_key"],
        ),
    ):
        inspector = sa.inspect(bind)
        if any(
            constraint.get("name") == constraint_name
            for constraint in inspector.get_unique_constraints(table_name)
        ):
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table(table_name) as batch_op:
                    batch_op.drop_constraint(constraint_name, type_="unique")
            else:
                op.drop_constraint(constraint_name, table_name, type_="unique")
        elif any(
            index.get("name") == constraint_name
            for index in inspector.get_indexes(table_name)
        ):
            op.drop_index(constraint_name, table_name=table_name)

    for table_name, column_name in (
        ("link_activity", "event_id"),
        ("link_shares", "event_id"),
        ("links", "idempotency_hash"),
        ("links", "idempotency_key"),
    ):
        if column_name in {
            column["name"]
            for column in sa.inspect(bind).get_columns(table_name)
        }:
            if bind.dialect.name == "sqlite":
                with op.batch_alter_table(table_name) as batch_op:
                    batch_op.drop_column(column_name)
            else:
                op.drop_column(table_name, column_name)
