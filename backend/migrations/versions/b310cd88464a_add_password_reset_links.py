"""replace password reset codes with one-time links

Revision ID: b310cd88464a
Revises: d757fc670deb
Create Date: 2026-12-12 10:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "b310cd88464a"
down_revision: Union[str, Sequence[str], None] = "d757fc670deb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_index_if_missing(
    name: str,
    table: str,
    columns: list[str],
    *,
    unique: bool = False,
) -> None:
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=unique)


def upgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("password_reset_links"):
        op.create_table(
            "password_reset_links",
            sa.Column("reset_link_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.user_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("reset_link_id"),
        )
    _create_index_if_missing(
        "ix_password_reset_links_user_id",
        "password_reset_links",
        ["user_id"],
    )
    _create_index_if_missing(
        "ix_password_reset_links_token_hash",
        "password_reset_links",
        ["token_hash"],
        unique=True,
    )


def downgrade() -> None:
    if sa.inspect(op.get_bind()).has_table("password_reset_links"):
        op.drop_index(
            "ix_password_reset_links_token_hash",
            table_name="password_reset_links",
        )
        op.drop_index(
            "ix_password_reset_links_user_id",
            table_name="password_reset_links",
        )
        op.drop_table("password_reset_links")
