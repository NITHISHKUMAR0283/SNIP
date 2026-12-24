"""store report CSVs in MinIO

Revision ID: 7e4c9a1b2d60
Revises: 35c1a8e7d902
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "7e4c9a1b2d60"
down_revision: Union[str, Sequence[str], None] = "35c1a8e7d902"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column("storage_object_name", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("reports", "storage_object_name")
