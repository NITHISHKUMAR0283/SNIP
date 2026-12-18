"""add password reset challenges

Revision ID: d757fc670deb
Revises: 556ec8098a2e
Create Date: 2026-12-11 22:39:41.464326

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "d757fc670deb"
down_revision: Union[str, Sequence[str], None] = "556ec8098a2e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_index_if_missing(name: str, table: str, columns: list[str]) -> None:
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes(table)}
    if name not in indexes:
        op.create_index(name, table, columns, unique=False)


def upgrade() -> None:
    """Upgrade schema."""
    if not sa.inspect(op.get_bind()).has_table("password_reset_challenges"):
        op.create_table(
            "password_reset_challenges",
            sa.Column("challenge_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("code_hash", sa.String(length=255), nullable=False),
            sa.Column(
                "created_at",
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "failed_attempts",
                sa.Integer(),
                server_default=sa.text("0"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.user_id"],
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("challenge_id"),
        )
    _create_index_if_missing(
        op.f("ix_password_reset_challenges_user_id"),
        "password_reset_challenges",
        ["user_id"],
    )


def downgrade() -> None:
    """Downgrade schema."""
    if sa.inspect(op.get_bind()).has_table("password_reset_challenges"):
        index_name = op.f("ix_password_reset_challenges_user_id")
        indexes = {
            index["name"]
            for index in sa.inspect(op.get_bind()).get_indexes(
                "password_reset_challenges"
            )
        }
        if index_name in indexes:
            op.drop_index(index_name, table_name="password_reset_challenges")
        op.drop_table("password_reset_challenges")
