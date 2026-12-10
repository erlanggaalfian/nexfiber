"""Lebarkan rujukan profil perangkat di onus ke 64.

e2130a000008 melebarkan speed_profiles.device_profile_id ke 64
tetapi melewatkan cerminnya di onus.line_profile_id dan
srv_profile_id (String(50)): authorize atau apply-speed-profile
dengan profil nama 48-61 karakter sukses di perangkat lalu gagal
commit DataError 22001, dan retry deterministik gagal lagi
selamanya padahal ONU sudah terotorisasi di OLT.

Revision ID: e2130a000013
Revises: e2130a000012
Create Date: 2026-12-04
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000013"
down_revision: Union[str, None] = "e2130a000012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("onus", "line_profile_id",
                    type_=sa.String(64), existing_type=sa.String(50))
    op.alter_column("onus", "srv_profile_id",
                    type_=sa.String(64), existing_type=sa.String(50))


def downgrade() -> None:
    op.alter_column("onus", "srv_profile_id",
                    type_=sa.String(50), existing_type=sa.String(64))
    op.alter_column("onus", "line_profile_id",
                    type_=sa.String(50), existing_type=sa.String(64))
