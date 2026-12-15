"""jobs.zombie_until: akhir jendela zombie WorkerDied (putaran 323 C1).

Revision ID: e2130a000067
Revises: e2130a000066
Create Date: 2026-12-12
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000067"
down_revision: Union[str, None] = "e2130a000066"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("zombie_until", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("jobs", "zombie_until")
