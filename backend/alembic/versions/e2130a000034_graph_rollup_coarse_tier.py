"""Tingkat kasar rollup Graph Data per 240 menit.

Putaran 183 E: seri 1w (bucket 240) dan 1m (bucket 720) menyusun
bucketnya dari 8/24 baris rollup 30 menit per ONU; tingkat dalam 1m
armada memindai 676 ribu baris rollup (terukur produksi 2026-12-08:
976 ms dingin) dan penghangat seri membayar agregasi yang sama tiap
30 detik. Tabel onu_graph_rollup_coarse menyimpan jumlah + hitungan
per (ONU, jenis, bucket 240 menit, posisi) yang diturunkan dari
rollup 30 menit, jadi rata-rata per bucket identik dengan penyusunan
dari tingkat halus dan masukan tingkat dalam menyusut 8x/24x.
Isinya murni turunan: refresh pertama sesudah deploy membangunnya
dari tingkat halus yang sudah ada (backfill jendela coarse kosong),
tanpa menyentuh histori mentah.

Revision ID: e2130a000034
Revises: e2130a000033
Create Date: 2026-12-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000034"
down_revision: Union[str, None] = "e2130a000033"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "onu_graph_rollup_coarse",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("onu_id", sa.BigInteger(),
                  sa.ForeignKey("onus.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("bucket_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("slot", sa.Integer(), nullable=True),
        sa.Column("port", sa.Integer(), nullable=True),
        sa.Column("sum_a", sa.Numeric(20, 2), nullable=True),
        sa.Column("n_a", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sum_b", sa.Numeric(20, 2), nullable=True),
        sa.Column("n_b", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "uq_onu_graph_rollup_coarse_onu_kind_bucket_pos",
        "onu_graph_rollup_coarse",
        ["onu_id", "kind", "bucket_start", "slot", "port"], unique=True,
        postgresql_nulls_not_distinct=True,
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"])
    op.create_index(
        "ix_onu_graph_rollup_coarse_kind_bucket_onu",
        "onu_graph_rollup_coarse", ["kind", "bucket_start", "onu_id"],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b", "slot", "port"])
    op.create_index(
        "ix_onu_graph_rollup_coarse_pon_scan", "onu_graph_rollup_coarse",
        ["slot", "port", "onu_id", sa.text("bucket_start DESC")],
        postgresql_include=["sum_a", "n_a", "sum_b", "n_b"],
        postgresql_where=sa.text("kind = 'traffic' AND slot IS NOT NULL"))
    op.create_index(
        "ix_onu_graph_rollup_coarse_legacy_scan", "onu_graph_rollup_coarse",
        ["onu_id", "bucket_start"],
        postgresql_where=sa.text("kind = 'traffic' AND slot IS NULL"))
    # Penyetelan autovacuum yang sama dengan tabel panas lain
    # (e2130a000025): refresh menghapus+menulis ulang bucket kasar
    # berjalan tiap 15 menit, dan bit all-visible halaman bucket
    # terakhir menentukan biaya index-only scan seri 1w/1m.
    op.execute(
        "ALTER TABLE onu_graph_rollup_coarse SET ("
        "autovacuum_vacuum_scale_factor = 0.02, "
        "autovacuum_vacuum_threshold = 500, "
        "autovacuum_vacuum_insert_scale_factor = 0.02, "
        "autovacuum_vacuum_insert_threshold = 500, "
        "autovacuum_analyze_scale_factor = 0.02, "
        "autovacuum_analyze_threshold = 500)")


def downgrade() -> None:
    op.drop_table("onu_graph_rollup_coarse")
