"""Indeks pemindaian PON untuk penyumbang seri trafik per PON (putaran 132 E).

Grafik trafik per PON (Detail OLT Monitoring) membuka dengan query
penyumbang: ONU mana saja yang punya sampel teratribusi PON ini pada
rentang. Bentuk lama DISTINCT atas rentang + predikat posisi + ANY
cakupan OLT memindai seluruh sampel OLT dalam rentang: terukur
produksi 2026-12-07 pada PON tersibuk TGR (122 penyumbang) 544,9 ms
rentang 30 hari dan 203,8 ms rentang 1 hari, 1,08 jt entri indeks
dikunjungi untuk 122 hasil, pada tiap muat grafik. Penyumbang rollup
di segmen armada PON membayar pemindaian serupa 83,0 ms.

Penyumbang kini dijawab loose index scan (graph_data_service
_pon_contributors): per ONU bercap PON ini cukup sampel terakhirnya
sebelum akhir rentang. Empat indeks parsial melayaninya:

- ix_onu_traffic_pon_scan (slot, port, onu_id, sampled_at DESC)
  INCLUDE bps WHERE slot IS NOT NULL: lompatan antar ONU bercap
  satu seek per ONU, dan agregasi mentah per PON index-only.
- ix_onu_traffic_legacy_scan (onu_id, sampled_at) WHERE slot IS
  NULL: probe EXISTS anggota warisan berhenti pada entri pertama;
  sampler hanya menulis baris bercap jadi indeks ini menyusut
  mengikuti retensi.
- ix_onu_graph_rollup_pon_scan (slot, port, onu_id, hour_start
  DESC) INCLUDE sum/n WHERE kind trafik bercap: pasangan rollup
  untuk penyumbang segmen dan tingkat dalam seri PON.
- ix_onu_graph_rollup_legacy_scan (onu_id, hour_start) WHERE kind
  trafik slot NULL: probe warisan pada rollup.

Tidak ada perubahan data atau kontrak: himpunan penyumbang identik
dengan bentuk lama (dibuktikan EXCEPT 0 baris beda pada data
produksi putaran 132).

Revision ID: e2130a000029
Revises: e2130a000028
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000029"
down_revision: Union[str, None] = "e2130a000028"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onu_traffic_pon_scan", "onu_traffic_history",
        ["slot", "port", "onu_id", sa.text("sampled_at DESC")],
        postgresql_include=["in_bps", "out_bps"],
        postgresql_where=sa.text("slot IS NOT NULL"))
    op.create_index(
        "ix_onu_traffic_legacy_scan", "onu_traffic_history",
        ["onu_id", "sampled_at"],
        postgresql_where=sa.text("slot IS NULL"))
    op.create_index(
        "ix_onu_graph_rollup_pon_scan", "onu_graph_rollup",
        ["slot", "port", "onu_id", sa.text("hour_start DESC")],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"],
        postgresql_where=sa.text("kind = 'traffic' AND slot IS NOT NULL"))
    op.create_index(
        "ix_onu_graph_rollup_legacy_scan", "onu_graph_rollup",
        ["onu_id", "hour_start"],
        postgresql_where=sa.text("kind = 'traffic' AND slot IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_onu_graph_rollup_legacy_scan",
                  table_name="onu_graph_rollup")
    op.drop_index("ix_onu_graph_rollup_pon_scan",
                  table_name="onu_graph_rollup")
    op.drop_index("ix_onu_traffic_legacy_scan",
                  table_name="onu_traffic_history")
    op.drop_index("ix_onu_traffic_pon_scan",
                  table_name="onu_traffic_history")
