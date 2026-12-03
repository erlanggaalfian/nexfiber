"""Indeks service-port nyata per ONU dan cap waktu health per sumber OLT.

service_port_indices: pengurangan attached-VLAN mencabut indeks
service-port nyata perangkat, bukan hitungan VLAN (indeks bisa tidak
kontigu). NULL berarti belum pernah disinkron dengan pencatatan indeks.

health_cli_at dan health_snmp_at: umur health OLT dihitung per sumber
(CLI untuk CPU/RAM/kartu, SNMP untuk suhu/uptime/sys/uplink) supaya
nilai lama satu sumber tidak tampil segar karena sumber lain terbaca.

Revision ID: h5b6c7d8e9f0
Revises: e2130a000004
Create Date: 2026-12-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "h5b6c7d8e9f0"
down_revision: Union[str, None] = "e2130a000004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("onus", sa.Column("service_port_indices", postgresql.JSONB(), nullable=True))
    op.add_column("olts", sa.Column("health_cli_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("olts", sa.Column("health_snmp_at", sa.DateTime(timezone=True), nullable=True))
    # Deskripsi perangkat bisa memuat token zona/ODP/alamat/kontak yang
    # panjang: batas 128 memotong token di tengah dan turunan tokennya
    # bisa membuat master salah. Lebarkan ke 512; penjaga token
    # terpotong tetap ada di lapisan sinkron untuk batas baru ini.
    op.alter_column("onus", "description", type_=sa.String(512))
    op.alter_column("onus", "device_description", type_=sa.String(512))


def downgrade() -> None:
    op.alter_column("onus", "device_description", type_=sa.String(128))
    op.alter_column("onus", "description", type_=sa.String(128))
    op.drop_column("olts", "health_snmp_at")
    op.drop_column("olts", "health_cli_at")
    op.drop_column("onus", "service_port_indices")
