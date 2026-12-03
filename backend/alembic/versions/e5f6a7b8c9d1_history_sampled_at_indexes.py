"""Index sampled_at untuk agregat Graph Data dan purge retensi histori.

Dua tabel histori hanya punya index (onu_id, sampled_at): tepat untuk seri
per ONU, tetapi agregat Graph Data tanpa filter ONU (rata-rata per bucket
seluruh cakupan) dan purge retensi (`sampled_at < cutoff`) memfilter
sampled_at saja, sehingga Postgres memindai seluruh tabel. Index baru
(sampled_at, onu_id) dengan INCLUDE kolom nilai membuat agregat itu
index-only dan purge bisa seek ke irisan tertua.

Dibuat CONCURRENTLY supaya sampler trafik (tulis tiap 5 menit) tidak
terblokir selama index dibangun di tabel yang sudah jutaan baris.

Revision ID: e5f6a7b8c9d1
Revises: e5f6a7b8c9d0
Create Date: 2026-12-03
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e5f6a7b8c9d1"
down_revision: Union[str, None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_onu_traffic_sampled_onu", "onu_traffic_history",
            ["sampled_at", "onu_id"],
            postgresql_concurrently=True,
            postgresql_include=["in_bps", "out_bps"],
        )
        op.create_index(
            "ix_onu_signal_sampled_onu", "onu_signal_history",
            ["sampled_at", "onu_id"],
            postgresql_concurrently=True,
            postgresql_include=["rx_power_dbm", "olt_rx_power_dbm"],
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index(
            "ix_onu_signal_sampled_onu", table_name="onu_signal_history",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_onu_traffic_sampled_onu", table_name="onu_traffic_history",
            postgresql_concurrently=True,
        )
