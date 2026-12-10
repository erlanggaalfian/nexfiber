"""Indeks parsial config_state untuk filter Configured not_configured.

Filter state=not_configured di daftar Configured (onu_repo._apply_filters:
config_state <> 'success' dalam cakupan OLT) adalah satu-satunya kolom
filter daftar ONU tanpa indeks, sehingga query-nya memindai himpunan
ter-scope. Indeks parsial (olt_id, config_state) hanya atas baris aktif
yang belum success mengikuti predikat query persis; himpunan
not_configured biasanya kecil, jadi indeksnya mungil dan biaya tulisnya
sepele.

Dibuat CONCURRENTLY mengikuti pola migrasi indeks lain: tabel onus
ditulis sampler dan sinkron berkala.

Revision ID: e2130a000006
Revises: e2130a000005
Create Date: 2026-12-04
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000006"
down_revision: Union[str, None] = "e2130a000005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS "
            "ix_onus_olt_config_state_active ON onus (olt_id, config_state) "
            "WHERE deleted_at IS NULL AND config_state <> 'success'")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "DROP INDEX CONCURRENTLY IF EXISTS ix_onus_olt_config_state_active")
