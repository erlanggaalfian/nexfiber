"""Simpan DNS sekunder TR-069 supaya tidak tertimpa simpan berikutnya.

DNSServers TR-098 adalah daftar koma (primer, sekunder, ...),
tetapi kolom wan_dns (String 45, putaran 282) hanya menyimpan
token pertama hasil derive. Modal Mode ONU mem-prefill DNS
primer itu saja, dan simpan static berikutnya lewat TR-069
mengirim DNSServers=primer saja sehingga DNS sekunder
perangkat terhapus diam-diam oleh perubahan sekecil WAN VLAN.
Kolom baru wan_dns_secondary menyimpan sisa daftar terbukti
perangkat (koma, kanonis); jalur wan_mode TR-069 mengirim
daftar utuh kembali bila DNS primer operator tidak berubah
dari simpanan, dan mengosongkan sekunder bila primer diganti
(operator memang memasang daftar baru). OMCI hanya mengenal
primary-dns, jadi simpan OMCI mengosongkan sekunder.

Revision ID: e2130a000060
Revises: e2130a000059
Create Date: 2026-12-10
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2130a000060"
down_revision: Union[str, None] = "e2130a000059"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "onus",
        sa.Column("wan_dns_secondary", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("onus", "wan_dns_secondary")
