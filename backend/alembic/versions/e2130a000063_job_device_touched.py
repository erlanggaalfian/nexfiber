"""Bukti persisten percobaan job bisa sudah menyentuh perangkat (299 C2).

Kolom jobs.device_may_be_touched menggantikan penilaian attempts
pada pembatalan job pending: attempts terhitung untuk kegagalan
validasi pra-device (penanda divergensi palsu) dan dikembalikan
requeue shutdown di tengah handler (penanda hilang padahal
perintah bisa sudah terkirim).

Backfill baris pending warisan: attempts >= 1 dan error_code
bukan kode validasi pra-device berarti percobaan sebelumnya
berakhir sesudah handler berjalan dengan kegagalan yang bukan
pra-device (error_code NULL pada pending ber-attempts berarti
requeue sesudah percobaan terhitung membersihkan kodenya;
konservatif ditandai). Baris shutdown warisan ber-attempts 0
tidak bisa dibedakan dari job segar dan tetap false; jendela
itu tertutup sesudah deploy karena penulis baru mengisi kolom
di titik berakhirnya klaim.

Revision ID: e2130a000063
Revises: e2130a000062
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "e2130a000063"
down_revision: Union[str, None] = "e2130a000062"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_PRE_DEVICE_CODES = (
    "ValidationAppError", "CommandValidationError", "NotFoundError",
    "ForbiddenError", "ConflictError", "NotSupportedError",
    "NotImplementedPhase2", "DeferExpiredError",
)


def upgrade() -> None:
    op.add_column(
        "jobs",
        sa.Column("device_may_be_touched", sa.Boolean(),
                  nullable=False, server_default=sa.text("false")),
    )
    codes = ", ".join(f"'{c}'" for c in _PRE_DEVICE_CODES)
    op.execute(
        "UPDATE jobs SET device_may_be_touched = true "
        "WHERE status = 'pending' AND attempts >= 1 "
        f"AND (error_code IS NULL OR error_code NOT IN ({codes}))"
    )


def downgrade() -> None:
    op.drop_column("jobs", "device_may_be_touched")
