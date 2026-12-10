"""Indeks GIN service_vlan_ids untuk gerbang egress VLAN.

Gerbang egress (require_vlan_egress) dan penjaga hapus VLAN mencari
ONU yang daftar service VLAN-nya memuat nomor VLAN tertentu lewat
operator contains JSONB (@>). Tanpa indeks, query itu memindai
seluruh baris onus. Indeks GIN parsial jsonb_path_ops mengikuti
predikat query (deleted_at IS NULL); jsonb_path_ops cukup untuk
operator @> dan lebih kecil dari opclass bawaan.

Dibuat CONCURRENTLY mengikuti pola migrasi indeks lain: tabel onus
ditulis sampler dan sinkron berkala.

Revision ID: e2130a000005
Revises: h5b6c7d8e9f0
Create Date: 2026-12-04
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000005"
down_revision: Union[str, None] = "h5b6c7d8e9f0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "ix_onus_service_vlan_ids_gin ON onus USING gin "
            "(service_vlan_ids jsonb_path_ops) WHERE deleted_at IS NULL")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS ix_onus_service_vlan_ids_gin")
