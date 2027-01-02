"""add segment translation_quality_note

Revision ID: 9b2e7a4c1d08
Revises: f2b4c9d1a7e3
Create Date: 2026-12-23 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "9b2e7a4c1d08"
down_revision: Union[str, None] = "f2b4c9d1a7e3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "segments",
        sa.Column("translation_quality_note", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("segments", "translation_quality_note")
