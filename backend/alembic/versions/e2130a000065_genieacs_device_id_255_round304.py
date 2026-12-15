"""Lebarkan onus.genieacs_device_id 100 -> 255 (putaran 304 B1).

Id device GenieACS berbentuk OUI-productclass-serial; product
class dan serial panjang membuat id melewati 100 karakter.
Kolom String(100) plus gerbang len<=100 di jalur binding
membuat device seperti itu tidak pernah terikat: panel
mengandalkan pencarian serial tiap buka dan cleanup yatim
tidak menemukan record-nya lewat binding. 255 menampung
bentuk id ACS yang wajar; gerbang binding memakai konstanta
GENIEACS_DEVICE_ID_MAX_LEN yang sama dengan lebar kolom.

Revision ID: e2130a000065
Revises: e2130a000064
Create Date: 2026-12-11
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000065"
down_revision: Union[str, None] = "e2130a000064"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "onus", "genieacs_device_id",
        existing_type=sa.String(length=100),
        type_=sa.String(length=255),
        existing_nullable=True)


def downgrade() -> None:
    # Binding ber-id >100 karakter tidak muat di lebar lama;
    # kosongkan dulu supaya downgrade tidak gagal di tengah.
    op.execute(
        "UPDATE onus SET genieacs_device_id = NULL "
        "WHERE length(genieacs_device_id) > 100")
    op.alter_column(
        "onus", "genieacs_device_id",
        existing_type=sa.String(length=255),
        type_=sa.String(length=100),
        existing_nullable=True)
