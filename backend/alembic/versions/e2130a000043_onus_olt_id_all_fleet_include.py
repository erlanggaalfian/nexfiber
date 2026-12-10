"""Indeks daftar id per OLT menjadi penutup sapuan armada Graph Data.

Putaran 225 E: larik armada seri Graph Data
(graph_data_service._fleet_arrays) membaca (created_at,
deleted_at) seluruh cakupan seri untuk menghitung penyebut
armada per bucket. Tanpa INCLUDE kedua kolom itu pada indeks
mana pun, sapuan cakupan penuh (Superadmin, kunci penghangat
seri) adalah seq scan heap onus. Heap onus produksi membengkak
(144 MB, 18.469 halaman untuk 4.730 baris), dan terukur
2026-12-09 seq scan itu membaca 17.717 halaman dari disk pada
tiap cache miss armada (113 ms): halaman heap tidak bertahan
di shared_buffers karena pemindaian histori jutaan baris
mengusirnya, dan penghangat seri membayar sapuan itu tiap
siklus 30 detik (TTL cache armada 30 detik). INCLUDE
created_at/deleted_at pada ix_onus_olt_id_all membuat sapuan
itu index-only atas 4.730 entri indeks. INCLUDE tidak ikut
urutan, jadi konsumen lama indeks ini (daftar id per OLT untuk
statistik ter-scope) tidak berubah semantiknya. created_at
tidak pernah berubah sesudah insert dan deleted_at hanya
berubah sekali per baris (perubahan itu sudah non-HOT lewat
indeks parsial deleted_at IS NULL), jadi pemeliharaan indeks
tidak bertambah berarti. Indeks dibuat ulang karena INCLUDE
tidak bisa ditambah ke indeks yang sudah ada (pola
e2130a000040).

Revision ID: e2130a000043
Revises: e2130a000042
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000043"
down_revision: Union[str, None] = "e2130a000042"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_olt_id_all", table_name="onus")
    op.create_index(
        "ix_onus_olt_id_all", "onus", ["olt_id", "id"],
        postgresql_include=["created_at", "deleted_at"])


def downgrade() -> None:
    op.drop_index("ix_onus_olt_id_all", table_name="onus")
    op.create_index("ix_onus_olt_id_all", "onus", ["olt_id", "id"])
