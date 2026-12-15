"""Indeks ekspresi host IP manajemen pada onus (putaran 661).

Kolom ip_address bertipe INET dan sah ber-netmask
(10.0.0.5/24, putaran 622/643), tetapi kesamaan INET Postgres
menilai netmask juga sehingga pemegang ber-netmask tidak pernah
sama dengan IP host polosnya. Pencocokan device TR-069 cadangan
IP manajemen, hitungan ambiguitas device asing, dan cek
pemegang IP manajemen statis kini menilai host(ip_address);
indeks ekspresi parsial ini memberi ketiganya probe indeks yang
sama seperti ix_onus_ip_active memberi perbandingan INET polos
sebelumnya, bukan pemindaian penuh. Semantik baris tidak
berubah; ini murni bentuk akses untuk perbandingan host.

Revision ID: e2130a000078
Revises: e2130a000077
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000078"
down_revision: Union[str, None] = "e2130a000077"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_ip_host_active", "onus",
        [sa.text("host(ip_address)")],
        postgresql_where=sa.text(
            "deleted_at IS NULL AND ip_address IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_onus_ip_host_active", table_name="onus")
