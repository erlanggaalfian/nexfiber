"""Kolom trio statis WAN/manajemen putaran 282 A/B.

Detail ONU hanya menyimpan wan_ip_address dan ip_address:
subnet mask, gateway, dan DNS pasangan statisnya tidak pernah
disimpan, jadi modal Mode ONU/Mgmt IP tidak bisa prefill trio
dan perubahan sekecil WAN VLAN pada ONU static menuntut
operator mengarang ulang trio (DNS kosong menghapus DNS
perangkat). Lima kolom nullable baru menyimpan trio terakhir
terbukti: wan_subnet_mask, wan_gateway, wan_dns (pasangan
wan_ip_address), mgmt_subnet_mask, mgmt_gateway (pasangan
ip_address). Ditulis writeback Mode ONU/Mgmt IP, sinkron CLI
(parser ip-host sudah memvalidasi trio sebagai kesatuan), dan
derive TR-069; mode terbukti bukan static mengosongkannya.
Baris lama mulai NULL (belum terbukti), terisi pada writeback
atau sinkron berikutnya. String(45) mengikuti wan_ip_address:
nilai yang masuk hanya bentuk kanonis tervalidasi aplikasi.

Revision ID: e2130a000058
Revises: e2130a000057
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000058"
down_revision: Union[str, None] = "e2130a000057"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    "wan_subnet_mask", "wan_gateway", "wan_dns",
    "mgmt_subnet_mask", "mgmt_gateway",
)


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column("onus", sa.Column(name, sa.String(45), nullable=True))


def downgrade() -> None:
    for name in reversed(_COLUMNS):
        op.drop_column("onus", name)
