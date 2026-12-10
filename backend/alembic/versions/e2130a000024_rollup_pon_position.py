"""Posisi PON pada rollup grafik (putaran 109, P6).

Seri trafik per PON sebelumnya mengatribusikan seluruh histori ONU
ke keanggotaan PON saat ini: ONU yang pindah PON membawa historinya
ke PON baru dan menghilangkannya dari PON lama. Histori trafik
sudah mencap slot/port saat sampel diambil (putaran 90); migrasi
ini menambah slot/port ke kunci rollup supaya agregat per PON
mengikuti cap itu. ONU yang pindah di tengah bucket menghasilkan
dua baris rollup bucket itu; seri armada/per-ONU menjumlahkannya
kembali per ONU di tingkat dalam.

Tidak ada backfill SQL: baris rollup lama ber-slot/port NULL dan
seri PON mengatribusikannya ke keanggotaan saat ini (perilaku lama)
sampai refresh_rollup pertama sesudah deploy membangun ulang
rollup trafik dari histori mentah lewat penanda
graph_rollup_position_v1 (graph_data_service._ensure_rollup_position).
Selama pembangunan ulang, _rollup_ready menjawab tidak siap dan
seri memakai agregasi mentah yang sudah teratribusi cap posisi.

Indeks histori trafik dan rollup diperluas INCLUDE slot/port
supaya jalur per PON tetap index-only.

Revision ID: e2130a000024
Revises: e2130a000023
Create Date: 2026-12-06
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000024"
down_revision: Union[str, None] = "e2130a000023"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("onu_graph_rollup",
                  sa.Column("slot", sa.Integer(), nullable=True))
    op.add_column("onu_graph_rollup",
                  sa.Column("port", sa.Integer(), nullable=True))
    op.drop_index("uq_onu_graph_rollup_onu_kind_hour",
                  table_name="onu_graph_rollup")
    op.create_index(
        "uq_onu_graph_rollup_onu_kind_hour_pos", "onu_graph_rollup",
        ["onu_id", "kind", "hour_start", "slot", "port"], unique=True,
        postgresql_nulls_not_distinct=True)
    op.drop_index("ix_onu_graph_rollup_kind_hour_onu",
                  table_name="onu_graph_rollup")
    op.create_index(
        "ix_onu_graph_rollup_kind_hour_onu", "onu_graph_rollup",
        ["kind", "hour_start", "onu_id"],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b", "slot", "port"])
    op.drop_index("ix_onu_traffic_onu_sampled_v2",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_onu_sampled_v2", "onu_traffic_history",
        ["onu_id", "sampled_at"],
        postgresql_include=["in_bps", "out_bps", "slot", "port"])
    op.drop_index("ix_onu_traffic_sampled_onu",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_sampled_onu", "onu_traffic_history",
        ["sampled_at", "onu_id"],
        postgresql_include=["in_bps", "out_bps", "slot", "port"])


def downgrade() -> None:
    op.drop_index("ix_onu_traffic_sampled_onu",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_sampled_onu", "onu_traffic_history",
        ["sampled_at", "onu_id"],
        postgresql_include=["in_bps", "out_bps"])
    op.drop_index("ix_onu_traffic_onu_sampled_v2",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_onu_sampled_v2", "onu_traffic_history",
        ["onu_id", "sampled_at"],
        postgresql_include=["in_bps", "out_bps"])
    op.drop_index("ix_onu_graph_rollup_kind_hour_onu",
                  table_name="onu_graph_rollup")
    op.create_index(
        "ix_onu_graph_rollup_kind_hour_onu", "onu_graph_rollup",
        ["kind", "hour_start", "onu_id"],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"])
    op.drop_index("uq_onu_graph_rollup_onu_kind_hour_pos",
                  table_name="onu_graph_rollup")
    # Baris terpisah per posisi (ONU pindah di tengah bucket) harus
    # digabung dulu sebelum kunci lama dipasang kembali: jumlah dan
    # hitungannya dijumlahkan ke baris pertama, sisanya dihapus.
    # Rollup murni turunan histori mentah, jadi penggabungan ini
    # hanya menjaga kunci lama tetap bisa dipasang.
    op.execute("""
        UPDATE onu_graph_rollup k SET
            sum_a = d.sum_a, n_a = d.n_a,
            sum_b = d.sum_b, n_b = d.n_b
        FROM (
            SELECT onu_id, kind, hour_start,
                   SUM(sum_a) AS sum_a, SUM(n_a) AS n_a,
                   SUM(sum_b) AS sum_b, SUM(n_b) AS n_b,
                   MIN(id) AS keep_id
            FROM onu_graph_rollup
            GROUP BY onu_id, kind, hour_start
            HAVING COUNT(*) > 1
        ) d
        WHERE k.id = d.keep_id
    """)
    op.execute("""
        DELETE FROM onu_graph_rollup r
        USING onu_graph_rollup k
        WHERE r.id > k.id AND r.onu_id = k.onu_id AND r.kind = k.kind
          AND r.hour_start = k.hour_start
    """)
    op.create_index(
        "uq_onu_graph_rollup_onu_kind_hour", "onu_graph_rollup",
        ["onu_id", "kind", "hour_start"], unique=True)
    op.drop_column("onu_graph_rollup", "port")
    op.drop_column("onu_graph_rollup", "slot")
