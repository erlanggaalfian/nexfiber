"""Indeks ekspresi lower(onu_type) untuk probe filter tipe ONU.

Putaran 189 E: _validate_onu_type_filter menilai keberadaan filter
tipe ONU Configured/ekspor dengan lower(onu_type) IN (...) atas
onus aktif. Indeks string ix_onus_onu_type_str_active tidak bisa
seek untuk ekspresi lower(), jadi Postgres memindai seluruh
indeks tipe dan menyaring di Filter (terukur produksi 2026-12-08:
9,9 ms, 2.610 baris terbaca, 1.918 terbuang filter, 1.133 buffer).
Bentuk Index Cond yang sama persis pada ejaan persis terukur
2,1 ms dengan 258 buffer. Indeks ekspresi parsial ini memberi
probe lower() bentuk Index Cond yang sama tanpa mengubah hasil:
predikat, DISTINCT, dan cakupan deleted_at tidak berubah.

Revision ID: e2130a000037
Revises: e2130a000036
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000037"
down_revision: Union[str, None] = "e2130a000036"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_lower_onu_type_active", "onus",
        [text("lower(onu_type)")],
        postgresql_where=text("deleted_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_onus_lower_onu_type_active", table_name="onus")
