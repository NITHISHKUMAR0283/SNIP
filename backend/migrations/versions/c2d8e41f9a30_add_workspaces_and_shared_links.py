"""add workspaces and shared links

Revision ID: c2d8e41f9a30
Revises: 0f4e62c81a1d
Create Date: 2026-12-13 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "c2d8e41f9a30"
down_revision: Union[str, Sequence[str], None] = "0f4e62c81a1d"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_table_if_missing(name: str, *columns, **kwargs) -> bool:
    if sa.inspect(op.get_bind()).has_table(name):
        return False
    op.create_table(name, *columns, **kwargs)
    return True


def _create_index_if_missing(name: str, table: str, columns: list[str]) -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=False)


def upgrade() -> None:
    workspaces_created = _create_table_if_missing(
        "workspaces",
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("tenant_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"]),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["users.user_id"],
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("workspace_id"),
        sa.UniqueConstraint("tenant_id", "name"),
    )
    if workspaces_created:
        _create_index_if_missing(
            "ix_workspaces_workspace_id", "workspaces", ["workspace_id"]
        )
        _create_index_if_missing("ix_workspaces_tenant_id", "workspaces", ["tenant_id"])

    memberships_created = _create_table_if_missing(
        "workspace_memberships",
        sa.Column("membership_id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("added_by_user_id", sa.Integer(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.workspace_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.user_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["added_by_user_id"], ["users.user_id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("membership_id"),
        sa.CheckConstraint(
            "role IN ('coordinator', 'member', 'viewer')",
            name="ck_workspace_memberships_role",
        ),
        sa.UniqueConstraint("workspace_id", "user_id"),
    )
    if memberships_created:
        _create_index_if_missing(
            "ix_workspace_memberships_workspace_id",
            "workspace_memberships",
            ["workspace_id"],
        )
        _create_index_if_missing(
            "ix_workspace_memberships_user_id",
            "workspace_memberships",
            ["user_id"],
        )

    links_created = _create_table_if_missing(
        "links",
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("workspace_id", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("destination_url", sa.Text(), nullable=False),
        sa.Column("alias", sa.String(length=50), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["workspace_id"], ["workspaces.workspace_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["users.user_id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("link_id"),
        sa.UniqueConstraint("alias"),
    )
    if links_created:
        _create_index_if_missing("ix_links_link_id", "links", ["link_id"])
        for column in ("workspace_id", "created_by_user_id"):
            _create_index_if_missing(f"ix_links_{column}", "links", [column])

    shares_created = _create_table_if_missing(
        "link_shares",
        sa.Column("share_id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("viewer_user_id", sa.Integer(), nullable=False),
        sa.Column("shared_by_user_id", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["links.link_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["viewer_user_id"], ["users.user_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["shared_by_user_id"], ["users.user_id"], ondelete="RESTRICT"
        ),
        sa.PrimaryKeyConstraint("share_id"),
        sa.UniqueConstraint("link_id", "viewer_user_id"),
    )
    if shares_created:
        _create_index_if_missing("ix_link_shares_link_id", "link_shares", ["link_id"])
        _create_index_if_missing(
            "ix_link_shares_viewer_user_id", "link_shares", ["viewer_user_id"]
        )

    activity_created = _create_table_if_missing(
        "link_activity",
        sa.Column("activity_id", sa.Integer(), nullable=False),
        sa.Column("link_id", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("action", sa.String(length=30), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["links.link_id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.user_id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("activity_id"),
    )
    if activity_created:
        _create_index_if_missing(
            "ix_link_activity_link_id", "link_activity", ["link_id"]
        )

    op.execute(
        sa.text(
            """
            INSERT INTO workspaces
                (tenant_id, name, description, created_by_user_id, created_at)
            SELECT t.tenant_id, t.tenant_name, '',
                   (
                       SELECT u.user_id
                       FROM users AS u
                       JOIN roles AS r ON r.role_id = u.role_id
                       WHERE u.tenant_id = t.tenant_id
                         AND lower(r.role_name) = 'admin'
                       ORDER BY u.user_id
                       LIMIT 1
                   ),
                   CURRENT_TIMESTAMP
            FROM tenants AS t
            WHERE NOT EXISTS (
                SELECT 1 FROM workspaces AS w WHERE w.tenant_id = t.tenant_id
            )
            """
        )
    )
    op.execute(
        sa.text(
            """
            INSERT INTO workspace_memberships
                (workspace_id, user_id, role, added_by_user_id, created_at)
            SELECT w.workspace_id, u.user_id,
                   CASE WHEN lower(r.role_name) = 'admin' THEN 'coordinator'
                        ELSE 'member' END,
                   w.created_by_user_id, CURRENT_TIMESTAMP
            FROM workspaces AS w
            JOIN users AS u ON u.tenant_id = w.tenant_id
            JOIN roles AS r ON r.role_id = u.role_id
            WHERE NOT EXISTS (
                SELECT 1 FROM workspace_memberships AS m
                WHERE m.workspace_id = w.workspace_id AND m.user_id = u.user_id
            )
            """
        )
    )


def downgrade() -> None:
    op.drop_table("link_activity")
    op.drop_table("link_shares")
    op.drop_table("links")
    op.drop_table("workspace_memberships")
    op.drop_table("workspaces")
