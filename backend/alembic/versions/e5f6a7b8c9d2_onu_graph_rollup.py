"""Tabel rollup per jam untuk seri Graph Data rentang panjang.

Seri 1m mengagregasi 30 hari sampel mentah setiap halaman dibuka
(terukur 1797 ms trafik dan 931 ms sinyal di produksi 2026-12-03).
onu_graph_rollup menyimpan jumlah + hitungan per (ONU, jenis, jam)
sebagai turunan murni dari onu_traffic_history/onu_signal_history;
scheduler worker mengisinya (backfill pada jalan pertama) dan seri
bucket >= 1 jam membacanya bila cakupannya lengkap, selain itu jatuh
kembali ke agregasi mentah. Tabel kosong pada deploy pertama aman:
jalur mentah tetap melayani sampai backfill selesai.

Revision ID: e5f6a7b8c9d2
Revises: e5f6a7b8c9d1
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e5f6a7b8c9d2"
down_revision: Union[str, None] = "e5f6a7b8c9d1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "onu_graph_rollup",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("onu_id", sa.BigInteger(), sa.ForeignKey("onus.id"), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("hour_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sum_a", sa.Numeric(20, 2), nullable=True),
        sa.Column("n_a", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sum_b", sa.Numeric(20, 2), nullable=True),
        sa.Column("n_b", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "uq_onu_graph_rollup_onu_kind_hour", "onu_graph_rollup",
        ["onu_id", "kind", "hour_start"], unique=True,
    )
    op.create_index(
        "ix_onu_graph_rollup_kind_hour_onu", "onu_graph_rollup",
        ["kind", "hour_start", "onu_id"],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"],
    )


def downgrade() -> None:
    op.drop_index("ix_onu_graph_rollup_kind_hour_onu", table_name="onu_graph_rollup")
    op.drop_index("uq_onu_graph_rollup_onu_kind_hour", table_name="onu_graph_rollup")
    op.drop_table("onu_graph_rollup")
