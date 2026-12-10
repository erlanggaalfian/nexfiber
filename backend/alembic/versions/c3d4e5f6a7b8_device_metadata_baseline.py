"""Potret name/description perangkat untuk auto-sinkron perubahan CLI.

Keputusan pemilik 2026-12-03: perubahan nama, deskripsi, ODP, WAN, dan
metadata lain yang dilakukan di luar aplikasi (mis. CLI langsung) harus
masuk otomatis pada sinkron berikutnya. `device_name`/`device_description`
menyimpan nilai perangkat terakhir yang terlihat sinkron; sinkron hanya
mengadopsi nilai perangkat bila berbeda dari potret ini, sehingga edit
kolom DB lewat aplikasi tidak tertimpa selama perangkat tidak berubah.

Backfill potret dari kolom DB saat ini: perubahan CLI yang sudah terjadi
sebelum migrasi ini (nilai perangkat != nilai DB) langsung teradopsi pada
sinkron pertama sesudah deploy, sedangkan baris yang sudah selaras tidak
berubah.

Revision ID: c3d4e5f6a7b8
Revises: c2d3e4f5a6b7
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d4e5f6a7b8"
down_revision: Union[str, None] = "c2d3e4f5a6b7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("onus", sa.Column("device_name", sa.String(100), nullable=True))
    op.add_column("onus", sa.Column("device_description", sa.String(128), nullable=True))
    op.execute("UPDATE onus SET device_name = name, device_description = description")


def downgrade() -> None:
    op.drop_column("onus", "device_description")
    op.drop_column("onus", "device_name")
