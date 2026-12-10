"""Indeks parsial probe jadwal save/backup pada jobs.

Putaran 270 E: gerbang save per jam (tick 5 menit) membaca
max(created_at) save_olt_config sukses per OLT dan catch-up
backup harian (per jam) membaca bukti backup_olt_config hari
ini per OLT. Keduanya menyaring (olt_id, job_type, status,
created_at) atas tabel jobs yang mayoritasnya job sinkron
semenit (181 ribu baris produksi 2026-12-10), sehingga indeks
umum (olt_id, created_at)/(olt_id, id) memindai seluruh entri
OLT itu dan menyaring job_type/status per baris pada tiap
tick. Indeks parsial per tipe ini hanya memuat baris
save/backup yang relevan (segelintir per hari); max() dan
rentang created_at-nya terjawab dari ujung indeks.

Revision ID: e2130a000052
Revises: e2130a000051
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000052"
down_revision: Union[str, None] = "e2130a000051"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_save_success_olt_created", "jobs",
        ["olt_id", "created_at"],
        postgresql_where=text(
            "job_type = 'save_olt_config' AND status = 'success'"))
    op.create_index(
        "ix_jobs_backup_cover_olt_created", "jobs",
        ["olt_id", "created_at"],
        postgresql_where=text(
            "job_type = 'backup_olt_config' AND status IN "
            "('success','pending','running')"))


def downgrade() -> None:
    op.drop_index("ix_jobs_backup_cover_olt_created", table_name="jobs")
    op.drop_index("ix_jobs_save_success_olt_created", table_name="jobs")
