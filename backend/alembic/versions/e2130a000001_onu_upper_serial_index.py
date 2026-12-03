"""Indeks ekspresi upper(serial_number) untuk anti-join pending.

Audit kinerja putaran kelima (2026-12-03): predikat pending yang
terlihat (_pending_visible di onu_repo) adalah EXISTS berkorelasi
dengan upper(Onu.serial_number) = upper(UnconfiguredOnu.serial_number),
dan fallback resolusi serial berhuruf campuran memakai
upper(serial_number) = kanonis. Indeks btree serial biasa tidak bisa
seek untuk ekspresi upper(), jadi anti-join itu memindai onus per
baris pending pada tiap muat Unconfigured, hitungan dashboard, dan
scan sync_unconfigured tiap menit. Indeks ekspresi parsial
(upper(serial_number), olt_id) WHERE deleted_at IS NULL membuat
keduanya probe indeks. Serial tersimpan sudah kanonis uppercase
sejak f0a1b2c3d4e5, tetapi baris lama berhuruf campuran adalah
alasan fallback upper() tetap ada, jadi indeksnya mengikuti bentuk
query-nya, bukan bentuk datanya.

Dibuat CONCURRENTLY: onus ditulis sampler dan sinkron berkala.

Revision ID: e2130a000001
Revises: d1820b000002
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000001"
down_revision: Union[str, None] = "d1820b000002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.create_index(
            "ix_onus_upper_serial_olt_active", "onus",
            [sa.text("upper(serial_number)"), "olt_id"],
            postgresql_concurrently=True,
            postgresql_where=sa.text("deleted_at IS NULL"))


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("ix_onus_upper_serial_olt_active", table_name="onus",
                      postgresql_concurrently=True)
