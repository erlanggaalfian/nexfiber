"""Identitas serial-posisi pada histori trafik (putaran 90).

Baseline delta sampler histori sebelumnya berkunci onu_id saja:
sesudah replace-sn (serial berganti pada baris yang sama) atau move
(posisi berganti, serial sama), sampel pertama identitas baru
dihitung melawan counter entri posisi lama dan bisa menghasilkan
lonjakan bps karangan yang lolos uji setengah-modulus pada counter
32-bit. Kolom identitas (serial_number, slot, port, onu_index)
mencatat identitas saat sampel diambil; sampler hanya menghitung
delta bila identitas sampel sebelumnya sama persis. Baris lama
ber-NULL: identitas tidak diketahui, delta pertamanya jujur None.

Revision ID: e2130a000021
Revises: e2130a000020
Create Date: 2026-12-06
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000021"
down_revision: Union[str, None] = "e2130a000020"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("onu_traffic_history",
                  sa.Column("serial_number", sa.String(32), nullable=True))
    op.add_column("onu_traffic_history",
                  sa.Column("slot", sa.Integer(), nullable=True))
    op.add_column("onu_traffic_history",
                  sa.Column("port", sa.Integer(), nullable=True))
    op.add_column("onu_traffic_history",
                  sa.Column("onu_index", sa.Integer(), nullable=True))


def downgrade() -> None:
    op.drop_column("onu_traffic_history", "onu_index")
    op.drop_column("onu_traffic_history", "port")
    op.drop_column("onu_traffic_history", "slot")
    op.drop_column("onu_traffic_history", "serial_number")
