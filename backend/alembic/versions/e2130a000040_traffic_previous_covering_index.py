"""Indeks histori trafik per ONU menjadi penutup probe sampler.

Putaran 210 E: probe sampel sebelumnya sampler trafik
(_previous, DISTINCT ON per ONU tiap siklus 5 menit per OLT)
membaca in_octets/out_octets/serial_number/onu_index di samping
slot/port, tetapi indeks ix_onu_traffic_onu_sampled_v2 hanya
meng-INCLUDE in_bps/out_bps/slot/port. Setiap baris jendela
DISTINCT ON karena itu membayar kunjungan heap acak hanya untuk
membaca counter baseline delta-nya. INCLUDE keempat kolom itu
membuat probe index-only; INCLUDE tidak ikut urutan/keunikan,
jadi semantik indeks tidak berubah. Indeks dibuat ulang karena
INCLUDE tidak bisa ditambah ke indeks yang sudah ada (pola
e2130a000032).

Revision ID: e2130a000040
Revises: e2130a000039
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000040"
down_revision: Union[str, None] = "e2130a000039"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_onu_traffic_onu_sampled_v2",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_onu_sampled_v2", "onu_traffic_history",
        ["onu_id", "sampled_at"],
        postgresql_include=["in_bps", "out_bps", "slot", "port",
                            "in_octets", "out_octets",
                            "serial_number", "onu_index"])


def downgrade() -> None:
    op.drop_index("ix_onu_traffic_onu_sampled_v2",
                  table_name="onu_traffic_history")
    op.create_index(
        "ix_onu_traffic_onu_sampled_v2", "onu_traffic_history",
        ["onu_id", "sampled_at"],
        postgresql_include=["in_bps", "out_bps", "slot", "port"])
