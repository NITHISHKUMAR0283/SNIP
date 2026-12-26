"""grant the API role access to link expiry schedules

Revision ID: f31a8b9d2c47
Revises: e42ac19d7b30
"""

from typing import Sequence, Union

from alembic import op


revision: str = "f31a8b9d2c47"
down_revision: Union[str, Sequence[str], None] = "e42ac19d7b30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "GRANT SELECT, INSERT, UPDATE, DELETE "
            "ON link_expiry_schedules TO snip_app"
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "REVOKE SELECT, INSERT, UPDATE, DELETE "
            "ON link_expiry_schedules FROM snip_app"
        )
