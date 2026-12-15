"""Predikat indeks sibuk-tulis memuat WorkerDied (289 C3).

ZOMBIE_EVIDENCE_ERROR_CODES bertambah WorkerDied pada
putaran 281, sehingga predikat EXISTS sibuk-tulis klaim dan
probe zombie menilai error_code IN (JobTimeoutError,
WorkerDied). Predikat itu tidak lagi mengimplikasikan
predikat parsial ix_jobs_write_busy_olt (status='running'
OR error_code='JobTimeoutError', migrasi 055), jadi Postgres
tidak bisa memakai indeksnya dan jalur klaim membayar
pemindaian riwayat per kandidat tulis. Indeks dibuat ulang
dengan predikat yang mengimplikasikan kedua query.

Revision ID: e2130a000061
Revises: e2130a000060
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000061"
down_revision: Union[str, None] = "e2130a000060"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INCLUDE = ["id", "job_type", "status", "error_code",
            "finished_at", "updated_at"]


def upgrade() -> None:
    op.drop_index("ix_jobs_write_busy_olt", table_name="jobs")
    op.create_index(
        "ix_jobs_write_busy_olt", "jobs", ["olt_id"],
        postgresql_where=text(
            "status = 'running' OR error_code IN "
            "('JobTimeoutError', 'WorkerDied')"),
        postgresql_include=_INCLUDE)


def downgrade() -> None:
    op.drop_index("ix_jobs_write_busy_olt", table_name="jobs")
    op.create_index(
        "ix_jobs_write_busy_olt", "jobs", ["olt_id"],
        postgresql_where=text(
            "status = 'running' OR error_code = 'JobTimeoutError'"),
        postgresql_include=_INCLUDE)
