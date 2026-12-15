"""Indeks ekspresi tipe ONU mengikuti predikat btrim (putaran 444).

Probe keberadaan filter tipe Configured dan pengelompokan
type-options menilai lower(btrim(onu_type)) sejak putaran 442
(ejaan tersimpan ber-spasi tepi tetap ditemukan), tetapi indeks
ekspresi parsial putaran 189 masih lower(onu_type). Postgres
hanya memakai indeks ekspresi bila ekspresinya cocok persis,
jadi probe yang dulu seek indeks kembali memindai seluruh
armada aktif pada tiap muat Configured berfilter tipe dan
GROUP BY type-options kehilangan sapuan index-only berurutan.
Indeks yang sama dibangun ulang dengan ekspresi yang dinilai
query kini; nama, predikat parsial, dan INCLUDE tidak berubah,
jadi tidak ada konsumen lain yang bergeser. Tidak ada lagi
query yang menilai lower(onu_type) tanpa btrim.

Revision ID: e2130a000074
Revises: e2130a000073
Create Date: 2026-12-13
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000074"
down_revision: Union[str, None] = "e2130a000073"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_lower_onu_type_active", table_name="onus")
    op.create_index(
        "ix_onus_lower_onu_type_active", "onus",
        [text("lower(btrim(onu_type))")],
        postgresql_where=text("deleted_at IS NULL"),
        postgresql_include=["olt_id", "onu_type"])


def downgrade() -> None:
    op.drop_index("ix_onus_lower_onu_type_active", table_name="onus")
    op.create_index(
        "ix_onus_lower_onu_type_active", "onus",
        [text("lower(onu_type)")],
        postgresql_where=text("deleted_at IS NULL"),
        postgresql_include=["olt_id", "onu_type"])
