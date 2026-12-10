"""Indeks IP manajemen dan hitungan TR-069 pada onus (putaran 93 E).

Dua jalur baca Settings TR-069 sebelumnya memindai onus penuh:
pencocokan device cadangan IP manajemen membandingkan
CAST(ip_address AS VARCHAR) sehingga cabang OR-nya tidak bisa
memakai indeks, dan hitungan ONU TR-069 pada status menyaring
config_method tanpa indeks pendukung. Kode putaran ini
membandingkan INET langsung atas IP kanonis; indeks parsial
ix_onus_ip_active memberi cabang IP itu probe indeks (BitmapOr
dengan cabang serial) dan ikut melayani cek pemegang IP
manajemen statis. ix_onus_tr069_method_active (olt_id) parsial
config_method='tr069' menjawab hitungan status index-only
termasuk saringan scope OLT. Kedua indeks parsial pada himpunan
kecil, beban tulisnya terbatas pada baris ber-IP dan baris
TR-069. Semantik baris tidak berubah; ini murni bentuk akses.

Revision ID: e2130a000023
Revises: e2130a000022
Create Date: 2026-12-06
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000023"
down_revision: Union[str, None] = "e2130a000022"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_ip_active", "onus", ["ip_address"],
        postgresql_where=sa.text(
            "deleted_at IS NULL AND ip_address IS NOT NULL"))
    op.create_index(
        "ix_onus_tr069_method_active", "onus", ["olt_id"],
        postgresql_where=sa.text(
            "deleted_at IS NULL AND config_method = 'tr069'"))


def downgrade() -> None:
    op.drop_index("ix_onus_tr069_method_active", table_name="onus")
    op.drop_index("ix_onus_ip_active", table_name="onus")
