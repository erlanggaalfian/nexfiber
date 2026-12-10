"""Indeks unik rollup per ONU menjadi penutup (INCLUDE jumlah/hitungan).

Putaran 180 E: histori trafik per ONU rentang 7d/30d kini membaca
rollup lewat indeks unik (onu_id, kind, hour_start, slot, port).
Kolom yang dibaca agregasinya sum_a/n_a/sum_b/n_b tidak ada di
indeks itu, jadi tiap baris rollup membayar kunjungan heap acak
(terukur produksi 2026-12-08: batch 12 ONU 30 hari 114 ms bentuk
heap melawan 393 ms agregasi mentah). INCLUDE keempat kolom
membuat pemindaian per ONU index-only. INCLUDE tidak ikut
keunikan dan NULLS NOT DISTINCT dipertahankan, jadi semantik
unik tidak berubah; indeks dibuat ulang karena INCLUDE tidak
bisa ditambah ke indeks yang sudah ada.

Revision ID: e2130a000032
Revises: e2130a000031
Create Date: 2026-12-08
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000032"
down_revision: Union[str, None] = "e2130a000031"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("uq_onu_graph_rollup_onu_kind_hour_pos",
                  table_name="onu_graph_rollup")
    op.create_index(
        "uq_onu_graph_rollup_onu_kind_hour_pos", "onu_graph_rollup",
        ["onu_id", "kind", "hour_start", "slot", "port"], unique=True,
        postgresql_nulls_not_distinct=True,
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"])


def downgrade() -> None:
    op.drop_index("uq_onu_graph_rollup_onu_kind_hour_pos",
                  table_name="onu_graph_rollup")
    op.create_index(
        "uq_onu_graph_rollup_onu_kind_hour_pos", "onu_graph_rollup",
        ["onu_id", "kind", "hour_start", "slot", "port"], unique=True,
        postgresql_nulls_not_distinct=True)
