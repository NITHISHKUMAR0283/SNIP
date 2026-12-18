"""harden signup and setup links; enforce link row access

Revision ID: 8d2a4f6c1b90
Revises: c2d8e41f9a30
Create Date: 2026-12-14 14:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "8d2a4f6c1b90"
down_revision: Union[str, Sequence[str], None] = "c2d8e41f9a30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("password_setup_links") and "replaced_at" not in {
        column["name"] for column in inspector.get_columns("password_setup_links")
    }:
        op.add_column(
            "password_setup_links",
            sa.Column("replaced_at", sa.DateTime(timezone=True), nullable=True),
        )

    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        """
        DO $$
        BEGIN
            CREATE ROLE snip_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
        EXCEPTION
            WHEN duplicate_object THEN NULL;
        END
        $$;
        """
    )
    op.execute("ALTER ROLE snip_app NOLOGIN NOSUPERUSER NOBYPASSRLS")
    op.execute(
        """
        DO $$
        BEGIN
            EXECUTE format('GRANT snip_app TO %I', session_user);
        END
        $$;
        """
    )
    op.execute("GRANT USAGE ON SCHEMA public TO snip_app")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO snip_app")
    op.execute("GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO snip_app")

    op.execute("ALTER TABLE links ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE links FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS links_select_access ON links")
    op.execute("DROP POLICY IF EXISTS links_insert_access ON links")
    op.execute("DROP POLICY IF EXISTS links_update_access ON links")

    op.execute(
        """
        CREATE POLICY links_select_access ON links
        FOR SELECT
        USING (
            (
                current_setting('snip.allow_public_link_lookup', true) = 'true'
                AND deleted_at IS NULL
            )
            OR EXISTS (
                SELECT 1
                FROM workspace_memberships AS membership
                JOIN workspaces AS workspace
                  ON workspace.workspace_id = membership.workspace_id
                JOIN users AS actor ON actor.user_id = membership.user_id
                WHERE membership.workspace_id = links.workspace_id
                  AND membership.user_id =
                      NULLIF(current_setting('snip.user_id', true), '')::integer
                  AND actor.is_active IS TRUE
                  AND actor.status = 'ACTIVE'
                  AND actor.tenant_id = workspace.tenant_id
            )
            OR EXISTS (
                SELECT 1
                FROM link_shares AS share
                JOIN users AS viewer ON viewer.user_id = share.viewer_user_id
                JOIN workspace_memberships AS membership
                  ON membership.user_id = viewer.user_id
                 AND membership.role = 'viewer'
                JOIN workspaces AS viewer_workspace
                  ON viewer_workspace.workspace_id = membership.workspace_id
                JOIN workspaces AS link_workspace
                  ON link_workspace.workspace_id = links.workspace_id
                WHERE share.link_id = links.link_id
                  AND share.viewer_user_id =
                      NULLIF(current_setting('snip.user_id', true), '')::integer
                  AND (share.expires_at IS NULL OR share.expires_at > now())
                  AND membership.workspace_id <> links.workspace_id
                  AND viewer.is_active IS TRUE
                  AND viewer.status = 'ACTIVE'
                  AND viewer.tenant_id = viewer_workspace.tenant_id
                  AND viewer_workspace.tenant_id = link_workspace.tenant_id
            )
        )
        """
    )
    op.execute(
        """
        CREATE POLICY links_insert_access ON links
        FOR INSERT
        WITH CHECK (
            created_by_user_id =
                NULLIF(current_setting('snip.user_id', true), '')::integer
            AND EXISTS (
                SELECT 1
                FROM workspace_memberships AS membership
                JOIN workspaces AS workspace
                  ON workspace.workspace_id = membership.workspace_id
                JOIN users AS actor ON actor.user_id = membership.user_id
                WHERE membership.workspace_id = links.workspace_id
                  AND membership.user_id = created_by_user_id
                  AND membership.role IN ('coordinator', 'member')
                  AND actor.is_active IS TRUE
                  AND actor.status = 'ACTIVE'
                  AND actor.tenant_id = workspace.tenant_id
            )
        )
        """
    )
    op.execute(
        """
        CREATE POLICY links_update_access ON links
        FOR UPDATE
        USING (
            EXISTS (
                SELECT 1
                FROM workspace_memberships AS membership
                JOIN workspaces AS workspace
                  ON workspace.workspace_id = membership.workspace_id
                JOIN users AS actor ON actor.user_id = membership.user_id
                WHERE membership.workspace_id = links.workspace_id
                  AND membership.user_id =
                      NULLIF(current_setting('snip.user_id', true), '')::integer
                  AND membership.role IN ('coordinator', 'member')
                  AND (
                      membership.role = 'coordinator'
                      OR links.created_by_user_id = membership.user_id
                  )
                  AND actor.is_active IS TRUE
                  AND actor.status = 'ACTIVE'
                  AND actor.tenant_id = workspace.tenant_id
            )
        )
        WITH CHECK (
            EXISTS (
                SELECT 1
                FROM workspace_memberships AS membership
                JOIN workspaces AS workspace
                  ON workspace.workspace_id = membership.workspace_id
                JOIN users AS actor ON actor.user_id = membership.user_id
                WHERE membership.workspace_id = links.workspace_id
                  AND membership.user_id =
                      NULLIF(current_setting('snip.user_id', true), '')::integer
                  AND membership.role IN ('coordinator', 'member')
                  AND (
                      membership.role = 'coordinator'
                      OR links.created_by_user_id = membership.user_id
                  )
                  AND actor.is_active IS TRUE
                  AND actor.status = 'ACTIVE'
                  AND actor.tenant_id = workspace.tenant_id
            )
        )
        """
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS links_update_access ON links")
        op.execute("DROP POLICY IF EXISTS links_insert_access ON links")
        op.execute("DROP POLICY IF EXISTS links_select_access ON links")
        op.execute("ALTER TABLE links NO FORCE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE links DISABLE ROW LEVEL SECURITY")
        op.execute(
            """
            REVOKE SELECT, INSERT, UPDATE, DELETE
            ON ALL TABLES IN SCHEMA public FROM snip_app
            """
        )
        op.execute(
            """
            REVOKE USAGE, SELECT
            ON ALL SEQUENCES IN SCHEMA public FROM snip_app
            """
        )
        op.execute("REVOKE USAGE ON SCHEMA public FROM snip_app")
        op.execute(
            """
            DO $$
            BEGIN
                EXECUTE format('REVOKE snip_app FROM %I', session_user);
            END
            $$;
            """
        )
        op.execute("DROP ROLE IF EXISTS snip_app")

    inspector = sa.inspect(op.get_bind())
    if inspector.has_table("password_setup_links") and "replaced_at" in {
        column["name"] for column in inspector.get_columns("password_setup_links")
    }:
        op.drop_column("password_setup_links", "replaced_at")
