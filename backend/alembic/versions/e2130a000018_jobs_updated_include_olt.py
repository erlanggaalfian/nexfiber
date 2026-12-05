"""Indeks stream SSE jobs ikut memuat olt_id (putaran 72 E).

Fase 1 stream job (job_service._changed_keys) membaca (id,
updated_at) jendela overlap 15 menit tiap detik per klien lewat
ix_jobs_updated_id, tetapi saringan scope menambah olt_id IN (...)
yang tidak ada di indeks itu: klien ter-scope (Admin/User)
membayar heap fetch per baris jendela hanya untuk menyaring
olt_id, jadi klaim index-only indeks lama hanya berlaku untuk
Superadmin. INCLUDE (olt_id) membuat fase 1 index-only untuk
semua scope tanpa mengubah urutan keyset (updated_at, id).

Revision ID: e2130a000018
Revises: e2130a000017
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000018"
down_revision: Union[str, None] = "e2130a000017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_jobs_updated_id", table_name="jobs")
    op.create_index(
        "ix_jobs_updated_id", "jobs", ["updated_at", "id"],
        postgresql_include=["olt_id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_updated_id", table_name="jobs")
    op.create_index("ix_jobs_updated_id", "jobs", ["updated_at", "id"])
