"""Buang dua indeks onus yang tidak pernah dipilih planner.

ix_onus_olt_rx_active (parsial olt_rx_power_dbm NOT NULL): satu-
satunya konsumennya sortir Configured olt_rx, tetapi sortir itu
membutuhkan urutan penuh NULLS LAST plus window count atas
himpunan terfilter, yang tidak bisa diberikan indeks parsial
NOT NULL. EXPLAIN bentuk ter-scope dan tak ter-scope di produksi
sama-sama bitmap+sort, dan idx_scan indeks ini 0 sepanjang umur
statistik. Sortir olt_rx tetap dijawab sortir atas himpunan
terfilter seperti sebelumnya.

ix_onus_service_vlan_ids_gin (GIN jsonb_path_ops): kedua penjaga
service_vlan_ids @> [nomor] (hapus VLAN, pemegang IP manajemen
statis) selalu berpredikat olt_id atau ip_address yang sudah
terindeks dan ber-LIMIT 1, jadi probe per OLT/IP menjawabnya
tanpa GIN; bentuk tak ter-scope-nya hanya memindai baris aktif
pada aksi operator langka. idx_scan-nya 0 sepanjang umur
statistik produksi. GIN adalah indeks termahal dipelihara pada
UPDATE non-HOT onus (5,88 jt update sinkron tercatat), jadi
membuangnya memangkas biaya tulis tiap siklus sinkron tanpa
mengubah hasil query mana pun.

Revision ID: e2130a000027
Revises: e2130a000026
Create Date: 2026-12-07
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000027"
down_revision: Union[str, None] = "e2130a000026"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onus_olt_rx_active", table_name="onus")
    op.drop_index("ix_onus_service_vlan_ids_gin", table_name="onus")


def downgrade() -> None:
    op.create_index(
        "ix_onus_olt_rx_active", "onus", ["olt_rx_power_dbm"],
        postgresql_where="deleted_at IS NULL AND olt_rx_power_dbm IS NOT NULL",
        postgresql_include=["id"])
    op.create_index(
        "ix_onus_service_vlan_ids_gin", "onus", ["service_vlan_ids"],
        postgresql_using="gin",
        postgresql_ops={"service_vlan_ids": "jsonb_path_ops"},
        postgresql_where="deleted_at IS NULL")
