"""jobs.handler_started_at: penanda handler klaim sudah mulai jalan (putaran 179 C3).

Klaim yang commit-nya ambigu (pembatalan batas 30 detik
mendarat sesudah commit klaim) meninggalkan baris running
tanpa task eksekusi. Stale-release tidak bisa membedakannya
dari worker yang mati di tengah handler: job sekali-percobaan
(reboot) ditutup failed WorkerDied padahal perintah tidak
pernah terkirim dan worker hidup. Kolom ini diisi worker
tepat sebelum handler dipanggil dan dibersihkan tiap klaim
baru; stale-release me-requeue tanpa penalti baris basi
berpenanda NULL (handler tidak pernah jalan) dan tetap
menerminalkan yang penandanya terisi. Baris lama NULL:
baris running warisan saat deploy dipulihkan jalur shutdown
worker lama sebelum worker baru mengklaim, jadi NULL pada
baris running sesudah deploy berarti klaim yatim sungguhan.

Revision ID: e2130a000031
Revises: e2130a000030
Create Date: 2026-12-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000031"
down_revision: Union[str, None] = "e2130a000030"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("handler_started_at", sa.DateTime(timezone=True),
                  nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "handler_started_at")
