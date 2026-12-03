"""Index activity_logs untuk riwayat per ONU dan rujukan job.

Riwayat aksi per ONU di Detail ONU (`GET /api/onus/{serial}/logs`) memfilter
`onu_id` lalu mengurutkan `created_at` menurun; housekeeping memeriksa
rujukan `job_id` sebelum menghapus job lama. Keduanya tanpa index memindai
seluruh partisi activity_logs (retensi 1 tahun, tabel terpartisi per bulan).
Index non-unique pada tabel terpartisi menyebar ke tiap partisi.

Revision ID: d4e5f6a7b8c9
Revises: c3d4e5f6a7b8
Create Date: 2026-12-03
"""

from typing import Sequence, Union

from alembic import op

revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_activity_logs_onu_created", "activity_logs", ["onu_id", "created_at"]
    )
    op.create_index("ix_activity_logs_job_id", "activity_logs", ["job_id"])


def downgrade() -> None:
    op.drop_index("ix_activity_logs_job_id", table_name="activity_logs")
    op.drop_index("ix_activity_logs_onu_created", table_name="activity_logs")
