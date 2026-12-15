"""Indeks nama speed profile melipat ASCII saja (putaran 676).

Dua indeks unik parsial nama speed_profiles (per OLT+arah dan
global+arah) memakai lower(name). Identitas nama yang sama dinilai
cek duplikat, rujukan preset, get_or_create, dan merge sinkron di
aplikasi, dan lower() Postgres/Python memetakan K (U+212A tanda
Kelvin) menjadi k: profil warisan/sinkron "Kantor" menolak
pembuatan atau penggantian nama "Kantor" dalam scope yang sama dan
menyatu dengannya di pencocokan aplikasi. Ekspresi
translate(name, 'ABC...Z', 'abc...z') hanya menurunkan A-Z, persis
ascii_lower: "KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor"
identitas beda. Baris yang lolos indeks lama pasti lolos indeks
baru (lipatan ASCII lebih sempit).

Revision ID: e2130a000085
Revises: e2130a000084
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000085"
down_revision: Union[str, None] = "e2130a000084"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII = "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'"
_NAME = f"translate(name, {_ASCII})"


def _recreate(name_expr: str) -> None:
    op.drop_index("uq_speed_profile_olt_direction_name",
                  table_name="speed_profiles")
    op.create_index(
        "uq_speed_profile_olt_direction_name", "speed_profiles",
        ["olt_id", "direction", sa.text(name_expr)], unique=True,
        postgresql_where=sa.text("olt_id IS NOT NULL"))
    op.drop_index("uq_speed_profile_global_direction_name",
                  table_name="speed_profiles")
    op.create_index(
        "uq_speed_profile_global_direction_name", "speed_profiles",
        ["direction", sa.text(name_expr)], unique=True,
        postgresql_where=sa.text("olt_id IS NULL"))


def upgrade() -> None:
    _recreate(_NAME)


def downgrade() -> None:
    # Kembali ke lower(): bisa gagal bila sesudah upgrade lahir
    # pasangan yang hanya beda lipatan non-ASCII (K/k).
    _recreate("lower(name)")
