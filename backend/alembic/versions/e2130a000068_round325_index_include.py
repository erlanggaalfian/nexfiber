"""INCLUDE zombie_until dan pon_port_id pada indeks jalur panas (325 B325-3).

1. ix_jobs_write_busy_olt: predikat _zombie_until_active di
EXISTS klaim sibuk-tulis dan probe zombie membaca
zombie_until per kandidat, tetapi kolom itu (migrasi 067)
tidak ada di INCLUDE, jadi tiap klaim membayar heap fetch
yang tumbuh mengikuti riwayat baris bukti zombie terminal
(WorkerDied/JobTimeoutError tidak pernah keluar dari indeks
parsial ini). EXPLAIN DB tes: varian zombie_until menjawab
Index Scan, varian kolom ter-INCLUDE menjawab Index Only
Scan.

2. ix_onus_olt_id_all: legacy_ids seri PON Graph Data
membaca id ONU per pon_port_id termasuk yang
ter-soft-delete; kedua indeks berawalan pon_port_id
bersifat parsial deleted_at IS NULL sehingga tidak bisa
melayani query tanpa saringan itu dan tiap muat grafik PON
memindai heap onus penuh. pon_port_id di INCLUDE membuat
probe per-OLT dijawab index-only dari indeks ini.

Revision ID: e2130a000068
Revises: e2130a000067
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000068"
down_revision: Union[str, None] = "e2130a000067"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_BUSY_INCLUDE = ["id", "job_type", "status", "error_code",
                 "finished_at", "updated_at", "zombie_until"]
_BUSY_INCLUDE_OLD = ["id", "job_type", "status", "error_code",
                     "finished_at", "updated_at"]
_BUSY_WHERE = text(
    "status = 'running' OR error_code IN "
    "('JobTimeoutError', 'WorkerDied')")


def upgrade() -> None:
    op.drop_index("ix_jobs_write_busy_olt", table_name="jobs")
    op.create_index(
        "ix_jobs_write_busy_olt", "jobs", ["olt_id"],
        postgresql_where=_BUSY_WHERE,
        postgresql_include=_BUSY_INCLUDE)
    op.drop_index("ix_onus_olt_id_all", table_name="onus")
    op.create_index(
        "ix_onus_olt_id_all", "onus", ["olt_id", "id"],
        postgresql_include=["created_at", "deleted_at",
                            "pon_port_id"])


def downgrade() -> None:
    op.drop_index("ix_onus_olt_id_all", table_name="onus")
    op.create_index(
        "ix_onus_olt_id_all", "onus", ["olt_id", "id"],
        postgresql_include=["created_at", "deleted_at"])
    op.drop_index("ix_jobs_write_busy_olt", table_name="jobs")
    op.create_index(
        "ix_jobs_write_busy_olt", "jobs", ["olt_id"],
        postgresql_where=_BUSY_WHERE,
        postgresql_include=_BUSY_INCLUDE_OLD)
