"""Lebarkan kolom nama profil perangkat dan rujukan preset.

Nama speed profile aplikasi boleh 61 karakter; dengan suffix arah
(_DN/_UP) nama perangkatnya 64 karakter, tetapi device_profile_id
hanya String(50): push profil nama 48-61 membuat profil di perangkat
lalu gagal commit DataError 22001 dan retry gagal berulang. Preset
merujuk profil lewat nama di kolom String(50) yang sama sempitnya.

Revision ID: e2130a000008
Revises: e2130a000007
Create Date: 2026-12-04
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000008"
down_revision: Union[str, None] = "e2130a000007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("speed_profiles", "device_profile_id",
                    type_=sa.String(64), existing_type=sa.String(50))
    op.alter_column("onu_presets", "download_profile",
                    type_=sa.String(100), existing_type=sa.String(50))
    op.alter_column("onu_presets", "upload_profile",
                    type_=sa.String(100), existing_type=sa.String(50))


def downgrade() -> None:
    op.alter_column("onu_presets", "upload_profile",
                    type_=sa.String(50), existing_type=sa.String(100))
    op.alter_column("onu_presets", "download_profile",
                    type_=sa.String(50), existing_type=sa.String(100))
    op.alter_column("speed_profiles", "device_profile_id",
                    type_=sa.String(50), existing_type=sa.String(64))
