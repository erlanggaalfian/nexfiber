"""Buang indeks last_seen_at supaya sentuhan status semenit HOT-eligible.

Sinkron status tiap 60 detik menyentuh last_seen_at seluruh ONU
online satu OLT dalam satu UPDATE massal. Karena last_seen_at
berindeks (ix_onus_last_seen_active), update itu tidak memenuhi
syarat HOT: Postgres menulis versi tuple baru plus entri baru ke
seluruh indeks onus untuk tiap baris, tiap menit (putaran 72 E).
Indeks itu hanya melayani sortir Configured last_seen; tidak ada
filter rentang atas kolom ini di kode, dan sortir atas himpunan
terfilter (paling besar puluhan ribu baris) tetap murah tanpa
indeks. Semantik nilai tidak berubah.

fillfactor 85 menyisakan ruang halaman untuk rantai HOT pada
halaman yang ditulis sesudah migrasi ini (parameter penyimpanan
saja, tanpa rewrite tabel).

Revision ID: e2130a000019
Revises: e2130a000018
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000019"
down_revision: Union[str, None] = "e2130a000018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_last_seen_active", table_name="onus")
    op.execute("ALTER TABLE onus SET (fillfactor = 85)")


def downgrade() -> None:
    op.execute("ALTER TABLE onus SET (fillfactor = 100)")
    op.create_index(
        "ix_onus_last_seen_active", "onus", ["last_seen_at"],
        postgresql_where="deleted_at IS NULL",
        postgresql_include=["id"])
