"""Indeks unik username melipat ASCII saja (putaran 670).

uq_users_username_active dan uq_vpn_tunnels_username memakai
lower(username). lower() Postgres (locale ICU/glibc) memetakan
K (U+212A, tanda Kelvin) menjadi k, jadi baris warisan "Kadmin"
menolak pembuatan akun/tunnel "kadmin" sebagai konflik dan
lookup func.lower menyamakan keduanya, walau sisi Python sudah
ascii_lower sejak putaran 669. Ekspresi translate(username,
'ABC...Z', 'abc...z') hanya menurunkan A-Z, persis ascii_lower:
"Budi"/"budi" tetap konflik, "Kadmin"/"kadmin" identitas beda.
Baris yang lolos indeks lama pasti lolos indeks baru (lipatan
ASCII lebih sempit), jadi pembuatan indeks tidak bisa gagal
karena duplikat lama.

Revision ID: e2130a000079
Revises: e2130a000078
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000079"
down_revision: Union[str, None] = "e2130a000078"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII_LOWER = ("translate(username, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', "
                "'abcdefghijklmnopqrstuvwxyz')")


def upgrade() -> None:
    op.drop_index("uq_users_username_active", table_name="users")
    op.create_index(
        "uq_users_username_active", "users", [sa.text(_ASCII_LOWER)],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"))
    op.drop_index("uq_vpn_tunnels_username", table_name="vpn_tunnels")
    op.create_index(
        "uq_vpn_tunnels_username", "vpn_tunnels",
        [sa.text(_ASCII_LOWER)], unique=True)


def downgrade() -> None:
    # Kembali ke lower(username): bisa gagal bila sesudah upgrade
    # lahir pasangan yang hanya beda lipatan non-ASCII (K/k),
    # karena indeks lama menilai keduanya sama.
    op.drop_index("uq_vpn_tunnels_username", table_name="vpn_tunnels")
    op.create_index(
        "uq_vpn_tunnels_username", "vpn_tunnels",
        [sa.text("lower(username)")], unique=True)
    op.drop_index("uq_users_username_active", table_name="users")
    op.create_index(
        "uq_users_username_active", "users", [sa.text("lower(username)")],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"))
