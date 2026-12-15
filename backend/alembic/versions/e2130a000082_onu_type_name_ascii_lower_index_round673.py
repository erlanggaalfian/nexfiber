"""Indeks nama tipe ONU melipat ASCII saja (putaran 673).

uq_onu_type_name_lower memakai lower(name) dan indeks probe
ix_onus_lower_onu_type_active memakai lower(btrim(onu_type)).
Penulis sekarang membatasi nama tipe ke token ASCII, tetapi baris
katalog dan string onu_type warisan/manual bisa memuat karakter
non-ASCII, dan lower() Postgres memetakan K (U+212A tanda Kelvin)
menjadi k: tipe warisan "K609" menolak pembuatan "K609" sebagai
konflik dan probe filter menyamakan keduanya. Ekspresi
translate(..., 'ABC...Z', 'abc...z') hanya menurunkan A-Z, persis
ascii_lower: "K609"/"k609" tetap sama, "K609"/"K609" identitas
beda. Baris yang lolos indeks lama pasti lolos indeks baru
(lipatan ASCII lebih sempit).

Revision ID: e2130a000082
Revises: e2130a000081
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000082"
down_revision: Union[str, None] = "e2130a000081"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII = "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'"
_NAME = f"translate(name, {_ASCII})"
_TYPE = f"translate(btrim(onu_type), {_ASCII})"


def upgrade() -> None:
    op.drop_index("uq_onu_type_name_lower", table_name="onu_types")
    op.create_index(
        "uq_onu_type_name_lower", "onu_types",
        [sa.text(_NAME)], unique=True)
    op.drop_index("ix_onus_lower_onu_type_active", table_name="onus")
    op.create_index(
        "ix_onus_lower_onu_type_active", "onus",
        [sa.text(_TYPE)],
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_include=["olt_id", "onu_type"])


def downgrade() -> None:
    # Kembali ke lower(): bisa gagal bila sesudah upgrade lahir
    # pasangan yang hanya beda lipatan non-ASCII (K/k).
    op.drop_index("ix_onus_lower_onu_type_active", table_name="onus")
    op.create_index(
        "ix_onus_lower_onu_type_active", "onus",
        [sa.text("lower(btrim(onu_type))")],
        postgresql_where=sa.text("deleted_at IS NULL"),
        postgresql_include=["olt_id", "onu_type"])
    op.drop_index("uq_onu_type_name_lower", table_name="onu_types")
    op.create_index(
        "uq_onu_type_name_lower", "onu_types",
        [sa.text("lower(name)")], unique=True)
