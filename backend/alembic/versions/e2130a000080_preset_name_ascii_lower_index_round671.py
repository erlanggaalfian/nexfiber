"""Indeks unik nama preset melipat ASCII saja (putaran 671).

uq_onu_preset_owner_name_lower memakai lower(name). Nama preset
bebas, dan lower() Postgres memetakan K (U+212A, tanda Kelvin)
menjadi k, jadi preset "Kantor" menolak pembuatan "Kantor" milik
pemilik yang sama sebagai konflik, dan lookup aplikasi menyamakan
keduanya. Ekspresi translate(name, 'ABC...Z', 'abc...z') hanya
menurunkan A-Z, persis ascii_lower: "KANTOR"/"kantor" tetap
konflik, "Kantor"/"Kantor" identitas beda. Baris yang lolos
indeks lama pasti lolos indeks baru (lipatan ASCII lebih sempit).

Revision ID: e2130a000080
Revises: e2130a000079
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000080"
down_revision: Union[str, None] = "e2130a000079"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII_LOWER = ("translate(name, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', "
                "'abcdefghijklmnopqrstuvwxyz')")


def upgrade() -> None:
    op.drop_index("uq_onu_preset_owner_name_lower",
                  table_name="onu_presets")
    op.create_index(
        "uq_onu_preset_owner_name_lower", "onu_presets",
        ["owner_id", sa.text(_ASCII_LOWER)], unique=True)


def downgrade() -> None:
    # Kembali ke lower(name): bisa gagal bila sesudah upgrade lahir
    # pasangan yang hanya beda lipatan non-ASCII (K/k).
    op.drop_index("uq_onu_preset_owner_name_lower",
                  table_name="onu_presets")
    op.create_index(
        "uq_onu_preset_owner_name_lower", "onu_presets",
        ["owner_id", sa.text("lower(name)")], unique=True)
