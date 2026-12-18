"""allow the short-link redirect to report deleted links as gone

Revision ID: d4a9c2e6f183
Revises: c91e2b7a4d60
Create Date: 2026-12-18 09:20:00.000000

"""

from typing import Sequence, Union

from alembic import op


revision: str = "d4a9c2e6f183"
down_revision: Union[str, Sequence[str], None] = "c91e2b7a4d60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    if op.get_bind().dialect.name != "postgresql":
        return

    op.execute(
        """
        CREATE POLICY links_public_deleted_lookup ON links
        FOR SELECT
        USING (
            current_setting('snip.allow_deleted_link_lookup', true) = 'true'
            AND deleted_at IS NOT NULL
        )
        """
    )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS links_public_deleted_lookup ON links")
