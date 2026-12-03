"""Indeks parsial finished_at untuk purge job terminal.

Audit area B putaran keenam (2026-12-03): purge_jobs menyaring
status terminal + finished_at < cutoff per batch, tetapi tidak ada
indeks yang memuat finished_at, jadi tiap batch memindai seluruh
himpunan job terminal. Indeks parsial (finished_at) WHERE status
terminal melayani saringan itu tanpa membebani jalur klaim/stream.

Dibuat CONCURRENTLY: jobs ditulis worker terus-menerus.

Revision ID: e2130a000002
Revises: e2130a000001
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000002"
down_revision: Union[str, None] = "e2130a000001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_jobs_terminal_finished", "jobs",
            ["finished_at"],
            postgresql_concurrently=True,
            postgresql_where=sa.text(
                "status IN ('success','failed','cancelled')"),
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_jobs_terminal_finished", table_name="jobs",
            postgresql_concurrently=True,
        )
