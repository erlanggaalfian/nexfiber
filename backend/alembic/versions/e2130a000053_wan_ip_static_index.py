"""Indeks ekspresi btrim untuk penjaga IP WAN statis.

Putaran 271 B: static_wan_ip_holder dan varian any-VLAN
(putaran 265) menyaring btrim(wan_ip_address) per OLT di
bawah kunci advisory IP statis, termasuk recheck worker.
wan_ip_address adalah String(45) tanpa indeks: predikat
btrim dan wan_vlan dinilai lewat heap fetch atas subset
statis satu OLT pada tiap cek, memperpanjang waktu kunci
advisory dipegang. Indeks parsial ekspresi ini menjawab
kedua query holder index-only.

Revision ID: e2130a000053
Revises: e2130a000052
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000053"
down_revision: Union[str, None] = "e2130a000052"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_wan_ip_static_active", "onus",
        ["olt_id", text("btrim(wan_ip_address)")],
        postgresql_where=text(
            "deleted_at IS NULL AND wan_mode = 'static' "
            "AND wan_ip_address IS NOT NULL"),
        postgresql_include=["wan_vlan", "serial_number", "id"])


def downgrade() -> None:
    op.drop_index("ix_onus_wan_ip_static_active", table_name="onus")
