"""Indeks trigram external ID splitter putaran 417.

Pencarian q daftar splitter kini menilai nama ATAU external
ID (code), pola q zone putaran 302. Tanpa indeks pg_trgm
ILIKE '%...%' pada code memindai tabel penuh, sama seperti
permukaan pencarian lain yang ditutup d1820b000002 dan
e2130a000064.

Revision ID: e2130a000073
Revises: e2130a000072
Create Date: 2026-12-13
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000073"
down_revision: Union[str, None] = "e2130a000072"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    available = op.get_bind().execute(
        sa.text("SELECT 1 FROM pg_available_extensions WHERE name = 'pg_trgm'")
    ).scalar()
    if not available:
        op.execute(
            "DO $$ BEGIN RAISE NOTICE "
            "'pg_trgm tidak tersedia: indeks trigram pencarian dilewati'; "
            "END $$")
        return
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_splitters_code_trgm "
        "ON splitters USING gin (code gin_trgm_ops)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_splitters_code_trgm")
    # Ekstensi pg_trgm dibiarkan, sama seperti d1820b000002.
