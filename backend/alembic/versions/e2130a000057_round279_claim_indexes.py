"""Indeks parsial klaim job dua langkah putaran 279 E.

Urutan klaim lama (ORDER BY CASE tier aging, CASE FIFO,
priority, id) tidak bisa dilayani indeks mana pun: planner
mengambil himpunan pending runnable lewat ix_jobs_status_id
lalu mengurutkannya utuh pada tiap klaim (EXPLAIN produksi
2026-12-10: Limit -> Sort -> Hash Left Join -> Index Scan
ix_jobs_status_id). Saat pending segelintir sortir itu murah,
tetapi ledakan bulk (authorize/reboot ribuan ONU) membuat
tiap klaim mengurutkan ribuan baris berulang sampai ledakan
habis.

Klaim kini dua langkah berurutan indeks (job_repo._claim_stmts)
dengan semantik persis sama: tier aged (created_at <= now -
10 menit) FIFO created_at/priority/id lebih dulu, lalu tier
muda priority/id. Dua indeks parsial pending melayaninya:
ix_jobs_claim_aged (created_at, priority, id) dan
ix_jobs_claim_young (priority, id), keduanya INCLUDE kolom
saringan runnable (run_after, olt_id, job_type; tier muda
juga created_at untuk saringan tier-nya). Parsial
status='pending' membuat indeks tetap kecil (produksi
2026-12-10: pending 0 dari 187 ribu baris jobs) dan
pemeliharaannya satu entri per transisi status. Indeks lama
ix_jobs_claim (status, run_after, priority) dipertahankan:
ia melayani saringan status+run_after jalur lain dan
membuangnya bukan bagian perbaikan ini.

Revision ID: e2130a000057
Revises: e2130a000056
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000057"
down_revision: Union[str, None] = "e2130a000056"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_jobs_claim_aged", "jobs",
        ["created_at", "priority", "id"],
        postgresql_where=sa.text("status = 'pending'"),
        postgresql_include=["run_after", "olt_id", "job_type"],
    )
    op.create_index(
        "ix_jobs_claim_young", "jobs",
        ["priority", "id"],
        postgresql_where=sa.text("status = 'pending'"),
        postgresql_include=["run_after", "created_at",
                            "olt_id", "job_type"],
    )


def downgrade() -> None:
    op.drop_index("ix_jobs_claim_young", table_name="jobs")
    op.drop_index("ix_jobs_claim_aged", table_name="jobs")
