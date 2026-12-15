"""Indeks trigram permukaan pencarian putaran 302.

Pencarian server baru (A302-1..5) meng-ILIKE '%...%' pada
users.full_name, speed_profiles.name, onu_presets.name, dan
zones.external_id. Tanpa indeks pg_trgm pola itu memindai
tabel penuh, sama seperti permukaan pencarian lama yang
ditutup d1820b000002. Indeks GIN gin_trgm_ops membuat ILIKE
berawalan wildcard tetap bisa seek untuk pola >= 3 karakter.

Indeks users parsial deleted_at IS NULL mengikuti predikat
daftar user (_visible). Tabel master lain tidak punya
soft-delete pada jalur daftar ini.

Revision ID: e2130a000064
Revises: e2130a000063
Create Date: 2026-12-11
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000064"
down_revision: Union[str, None] = "e2130a000063"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (nama indeks, tabel, kolom, parsial deleted_at)
_INDEXES = (
    ("ix_users_full_name_trgm", "users", "full_name", True),
    ("ix_speed_profiles_name_trgm", "speed_profiles", "name", False),
    ("ix_onu_presets_name_trgm", "onu_presets", "name", False),
    ("ix_zones_external_id_trgm", "zones", "external_id", False),
)


def upgrade() -> None:
    # Pola d1820b000002: pg_trgm trusted di Postgres 13+,
    # tetapi build minimal tanpa contrib melewati indeks
    # dengan NOTICE jelas alih-alih menggagalkan upgrade.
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
    for name, table, column, partial in _INDEXES:
        where = " WHERE deleted_at IS NULL" if partial else ""
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} "
            f"USING gin ({column} gin_trgm_ops){where}")


def downgrade() -> None:
    for name, _table, _column, _partial in reversed(_INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    # Ekstensi pg_trgm dibiarkan, sama seperti d1820b000002.
