"""Indeks parsial probe jadwal mengikuti predikat query kini.

Putaran 273 E: dua indeks parsial putaran 270
(e2130a000052) tertinggal dari perubahan predikat putaran 272.
Gerbang save kini menilai max(coalesce(finished_at,
created_at)) (272 C3), tetapi kunci indeks save lama
(olt_id, created_at) tidak memuat finished_at sehingga tiap
baris save sukses membayar heap fetch per tick 5 menit.
Probe catch-up backup kini menghitung backup
cancelled-operator sebagai terpenuhi (272 C1), tetapi
predikat parsial indeks backup lama tidak memuat cabang itu
sehingga predikat query tidak lagi mengimplikasikan
predikat indeks dan probe jatuh ke pemindaian indeks umum
plus heap fetch status/error_message per baris.

Kunci save menjadi ekspresi coalesce yang sama persis
dengan query-nya; predikat backup diperlebar ke cabang
cancelled-operator (literal OPERATOR_CANCEL_MESSAGE di
job_repo). Nama indeks dipertahankan; downgrade
mengembalikan bentuk e2130a000052.

Revision ID: e2130a000054
Revises: e2130a000053
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000054"
down_revision: Union[str, None] = "e2130a000053"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index(
        "ix_jobs_save_success_olt_created", table_name="jobs")
    op.create_index(
        "ix_jobs_save_success_olt_created", "jobs",
        ["olt_id", text("coalesce(finished_at, created_at)")],
        postgresql_where=text(
            "job_type = 'save_olt_config' AND status = 'success'"))
    op.drop_index(
        "ix_jobs_backup_cover_olt_created", table_name="jobs")
    op.create_index(
        "ix_jobs_backup_cover_olt_created", "jobs",
        ["olt_id", "created_at"],
        postgresql_where=text(
            "job_type = 'backup_olt_config' AND (status IN "
            "('success','pending','running') OR (status = "
            "'cancelled' AND error_message = "
            "'Cancelled by operator'))"))


def downgrade() -> None:
    op.drop_index(
        "ix_jobs_backup_cover_olt_created", table_name="jobs")
    op.create_index(
        "ix_jobs_backup_cover_olt_created", "jobs",
        ["olt_id", "created_at"],
        postgresql_where=text(
            "job_type = 'backup_olt_config' AND status IN "
            "('success','pending','running')"))
    op.drop_index(
        "ix_jobs_save_success_olt_created", table_name="jobs")
    op.create_index(
        "ix_jobs_save_success_olt_created", "jobs",
        ["olt_id", "created_at"],
        postgresql_where=text(
            "job_type = 'save_olt_config' AND status = 'success'"))
