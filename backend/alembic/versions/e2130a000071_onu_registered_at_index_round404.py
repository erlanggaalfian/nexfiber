"""Indeks urutan auth_date daftar Configured (putaran 404).

Sortir bawaan Configured sejak 2026-12-12 adalah auth date
terbaru dulu (sort=-auth_date, registered_at), tetapi kolom itu
tidak punya indeks urutan: CTE halaman pencarian ONU
mematerialisasi dan mengurutkan seluruh armada aktif sebelum
LIMIT bisa berhenti. Terukur produksi 2026-12-12 (EXPLAIN
ANALYZE bentuk CTE halaman+total, halaman 50): 2.601 baris
aktif, Bitmap Heap Scan 1.314 blok heap, 1.326 buffer,
17,2 ms; bentuk berindeks serial yang sama menjawab 102 buffer
dan 2,0 ms. Indeks parsial ini memberi urutan persis yang
diminta sortir (registered_at DESC NULLS LAST, id pemecah
seri), dan INCLUDE olt_id/status/rx_power_dbm membuat
saringan scope/status/signal/state dinilai index-only pada
sapuan berurutan yang sama (pola ix_onus_serial_olt_active
putaran 249). registered_at hanya berubah saat authorize atau
token _authd_ perangkat; status/rx sudah kolom indeks lain
sehingga UPDATE-nya sudah non-HOT.

Revision ID: e2130a000071
Revises: e2130a000070
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000071"
down_revision: Union[str, None] = "e2130a000070"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_registered_at_active", "onus",
        [text("registered_at DESC NULLS LAST"), "id"],
        postgresql_where=text("deleted_at IS NULL"),
        postgresql_include=["olt_id", "status", "rx_power_dbm"])


def downgrade() -> None:
    op.drop_index("ix_onus_registered_at_active", table_name="onus")
