"""jobs.first_claimed_at: batas penundaan diukur dari klaim pertama (putaran 122).

Batas penundaan tanpa penalti (DEFER_MAX_AGE 30 menit, absolut
2 jam) sebelumnya diukur dari created_at. Job ekor antrean
tulis massal satu perangkat baru diklaim lebih dari 2 jam
sesudah dibuat; pemeriksaan penundaan pertamanya langsung
kedaluwarsa dan job gagal terminal walau antrean bergerak
sehat dan job itu baru mendapat giliran. Waktu menunggu klaim
bukan penundaan: kolom ini mencatat klaim pertama (diisi
claim_next, tidak pernah dibersihkan requeue) dan menjadi
jangkar batas penundaan. Baris lama NULL: worker jatuh kembali
ke created_at sampai klaim berikutnya mengisinya.

Revision ID: e2130a000026
Revises: e2130a000025
Create Date: 2026-12-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000026"
down_revision: Union[str, None] = "e2130a000025"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("first_claimed_at", sa.DateTime(timezone=True),
                  nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "first_claimed_at")
