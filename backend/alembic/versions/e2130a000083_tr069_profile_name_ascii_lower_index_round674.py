"""Indeks nama profil TR-069 melipat ASCII saja (putaran 674).

uq_tr069_profiles_name memakai lower(name). Identitas nama profil
hanya ditegakkan indeks itu (buat/ganti nama mengandalkan konflik
indeks lewat _profile_conflict; tidak ada lookup nama atau
get_or_create), dan lower() Postgres memetakan K (U+212A tanda
Kelvin) menjadi k: profil "Kantor" menolak pembuatan atau
penggantian nama "Kantor" sebagai konflik. Ekspresi
translate(name, 'ABC...Z', 'abc...z') hanya menurunkan A-Z, persis
ascii_lower: "KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor"
identitas beda. Baris yang lolos indeks lama pasti lolos indeks
baru (lipatan ASCII lebih sempit).

Revision ID: e2130a000083
Revises: e2130a000082
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000083"
down_revision: Union[str, None] = "e2130a000082"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII = "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'"
_NAME = f"translate(name, {_ASCII})"


def upgrade() -> None:
    op.drop_index("uq_tr069_profiles_name", table_name="tr069_profiles")
    op.create_index(
        "uq_tr069_profiles_name", "tr069_profiles",
        [sa.text(_NAME)], unique=True)


def downgrade() -> None:
    # Kembali ke lower(): bisa gagal bila sesudah upgrade lahir
    # pasangan yang hanya beda lipatan non-ASCII (K/k).
    op.drop_index("uq_tr069_profiles_name", table_name="tr069_profiles")
    op.create_index(
        "uq_tr069_profiles_name", "tr069_profiles",
        [sa.text("lower(name)")], unique=True)
