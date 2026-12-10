"""Port PON max_onus per port + pengaturan OLT (prototipe 2026-12-02).

Revision ID: a9b0c1d2e3f4
Revises: e8f9a0b1c2d3
Create Date: 2026-12-02
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a9b0c1d2e3f4"
down_revision: Union[str, None] = "e8f9a0b1c2d3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("pon_ports", sa.Column("max_onus", sa.Integer(), nullable=True))
    op.add_column(
        "olts",
        sa.Column("settings", postgresql.JSONB(), nullable=False, server_default="{}"),
    )


def downgrade() -> None:
    op.drop_column("olts", "settings")
    op.drop_column("pon_ports", "max_onus")
