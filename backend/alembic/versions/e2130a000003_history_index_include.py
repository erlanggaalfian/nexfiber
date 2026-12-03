"""INCLUDE kolom nilai pada indeks histori per-ONU dan source pada indeks sinyal armada.

Audit area E putaran ketujuh (2026-12-04), terukur EXPLAIN ANALYZE di
produksi: histori sinyal per-ONU 30 hari 404 ms (Bitmap Heap Scan,
2719 blok heap untuk 2759 baris) dan histori trafik per-ONU 30 hari
509 ms (8526 blok heap untuk 8526 baris). Baris satu ONU tersebar
satu per blok karena sampler menulis seluruh ONU per siklus, jadi
indeks (onu_id, sampled_at) tanpa INCLUDE memaksa kunjungan heap
acak per baris. INCLUDE kolom yang benar-benar dibaca agregasi
membuatnya index-only. Seri sinyal armada (sampled_at, onu_id)
sudah INCLUDE rx/olt_rx tetapi ekspresi nilai membaca source untuk
mengecualikan salinan status_change, jadi heap tetap dikunjungi;
source ikut di-INCLUDE. count(id) di signal_history_bucketed
diganti count() di kode supaya index-only benar-benar tercapai
(id PK non-null, hasil sama).

Indeks pengganti dibuat CONCURRENTLY dengan nama baru lalu indeks
lama di-drop CONCURRENTLY: sampler menulis tiap 5 menit dan poll
optik tiap 15 menit tidak boleh terblokir selama indeks dibangun
di tabel jutaan baris.

Revision ID: e2130a000003
Revises: e2130a000002
Create Date: 2026-12-04
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000003"
down_revision: Union[str, None] = "e2130a000002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_onu_traffic_onu_sampled_v2", "onu_traffic_history",
            ["onu_id", "sampled_at"],
            postgresql_concurrently=True,
            postgresql_include=["in_bps", "out_bps"],
        )
        op.create_index(
            "ix_onu_signal_onu_sampled_v2", "onu_signal_history",
            ["onu_id", "sampled_at"],
            postgresql_concurrently=True,
            postgresql_include=["rx_power_dbm", "tx_power_dbm",
                                "olt_rx_power_dbm", "status", "source"],
        )
        op.create_index(
            "ix_onu_signal_sampled_onu_v2", "onu_signal_history",
            ["sampled_at", "onu_id"],
            postgresql_concurrently=True,
            postgresql_include=["rx_power_dbm", "olt_rx_power_dbm", "source"],
        )
        op.drop_index(
            "ix_onu_traffic_onu_sampled", table_name="onu_traffic_history",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_onu_signal_onu_sampled", table_name="onu_signal_history",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_onu_signal_sampled_onu", table_name="onu_signal_history",
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_onu_traffic_onu_sampled", "onu_traffic_history",
            ["onu_id", "sampled_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_onu_signal_onu_sampled", "onu_signal_history",
            ["onu_id", "sampled_at"],
            postgresql_concurrently=True,
        )
        op.create_index(
            "ix_onu_signal_sampled_onu", "onu_signal_history",
            ["sampled_at", "onu_id"],
            postgresql_concurrently=True,
            postgresql_include=["rx_power_dbm", "olt_rx_power_dbm"],
        )
        op.drop_index(
            "ix_onu_traffic_onu_sampled_v2", table_name="onu_traffic_history",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_onu_signal_onu_sampled_v2", table_name="onu_signal_history",
            postgresql_concurrently=True,
        )
        op.drop_index(
            "ix_onu_signal_sampled_onu_v2", table_name="onu_signal_history",
            postgresql_concurrently=True,
        )
