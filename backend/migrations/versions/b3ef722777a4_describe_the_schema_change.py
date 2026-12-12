"""describe the schema change

Revision ID: b3ef722777a4
Revises: 
Create Date: 2026-12-11 16:06:37.464576

"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = 'b3ef722777a4'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
