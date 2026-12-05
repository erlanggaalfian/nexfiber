"""Indeks daftar jobs ter-scope dan probe aktif index-only (putaran 81 E).

Daftar jobs (list_jobs_with_total) menghitung window count atas
himpunan terfilter lalu mengurutkan id menurun. Bentuk indeks lama:
daftar tanpa filter status ter-scope (olt_id IN scope) hanya punya
ix_jobs_olt_created (olt_id, created_at), jadi hitungan index-only
tetap diikuti sortir id atas seluruh himpunan ter-scope; daftar
berfilter status memakai ix_jobs_status_id (status, id) tetapi
saringan scope/onu_id membaca olt_id/onu_id dari heap per baris
berstatus itu. Probe aktif per OLT/ONU (active_id_for_olt,
active_id_for_onu, count_running_for_olt) membaca job_type/status
sesudah seek olt_id/onu_id, juga dari heap.

Indeks baru ix_jobs_olt_id_id (olt_id, id) INCLUDE
(job_type, status, onu_id) memberi hitungan + urutan id menurun
index-only per OLT dan melayani probe aktif per OLT dari indeks
yang sama. ix_jobs_status_id dibuat ulang dengan INCLUDE
(olt_id, onu_id) supaya daftar berfilter status ter-scope tetap
index-only. ix_jobs_onu_created dibuat ulang dengan INCLUDE
(id, job_type, status, olt_id) untuk probe aktif per ONU dan
daftar terfilter onu_id. Semantik baris tidak berubah; ini murni
bentuk akses. Beban tulis: satu indeks tambahan dan dua indeks
lebih lebar pada tabel jobs yang sisipannya per menit per OLT,
bukan jalur tulis per ONU.

Revision ID: e2130a000020
Revises: e2130a000019
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000020"
down_revision: Union[str, None] = "e2130a000019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_olt_id_id", "jobs", ["olt_id", "id"],
        postgresql_include=["job_type", "status", "onu_id"])
    op.drop_index("ix_jobs_status_id", table_name="jobs")
    op.create_index(
        "ix_jobs_status_id", "jobs", ["status", "id"],
        postgresql_include=["olt_id", "onu_id"])
    op.drop_index("ix_jobs_onu_created", table_name="jobs")
    op.create_index(
        "ix_jobs_onu_created", "jobs", ["onu_id", "created_at"],
        postgresql_include=["id", "job_type", "status", "olt_id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_onu_created", table_name="jobs")
    op.create_index("ix_jobs_onu_created", "jobs", ["onu_id", "created_at"])
    op.drop_index("ix_jobs_status_id", table_name="jobs")
    op.create_index("ix_jobs_status_id", "jobs", ["status", "id"])
    op.drop_index("ix_jobs_olt_id_id", table_name="jobs")
