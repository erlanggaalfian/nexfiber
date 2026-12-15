"""Indeks nama master jaringan melipat ASCII saja (putaran 675).

Enam indeks unik parsial nama ip_pools, remote_acls, dan
voip_profiles (per OLT dan global, migrasi e2130a000004) memakai
lower(name). Identitas nama ketiga master hanya ditegakkan indeks
itu (buat/ganti nama mengandalkan konflik indeks menjadi 409 di
network_master_service; tidak ada cek nama terpakai, lookup nama,
get_or_create, resolusi, atau filter nama), dan lower() Postgres
memetakan K (U+212A tanda Kelvin) menjadi k: pool/ACL/profil
"Kantor" menolak pembuatan atau penggantian nama "Kantor" dalam
scope yang sama sebagai konflik. Ekspresi
translate(name, 'ABC...Z', 'abc...z') hanya menurunkan A-Z, persis
ascii_lower: "KANTOR"/"kantor" tetap sama, "Kantor"/"Kantor"
identitas beda. Baris yang lolos indeks lama pasti lolos indeks
baru (lipatan ASCII lebih sempit).

Revision ID: e2130a000084
Revises: e2130a000083
Create Date: 2026-12-15
"""
from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e2130a000084"
down_revision: Union[str, None] = "e2130a000083"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ASCII = "'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'"
_NAME = f"translate(name, {_ASCII})"

# (tabel, indeks per-OLT, indeks global)
_MASTERS = (
    ("ip_pools", "uq_ip_pools_olt_name", "uq_ip_pools_global_name"),
    ("remote_acls", "uq_remote_acls_olt_name",
     "uq_remote_acls_global_name"),
    ("voip_profiles", "uq_voip_profiles_olt_name",
     "uq_voip_profiles_global_name"),
)


def _recreate(name_expr: str) -> None:
    for table, olt_idx, global_idx in _MASTERS:
        op.drop_index(olt_idx, table_name=table)
        op.create_index(
            olt_idx, table, ["olt_id", sa.text(name_expr)], unique=True,
            postgresql_where=sa.text("olt_id IS NOT NULL"))
        op.drop_index(global_idx, table_name=table)
        op.create_index(
            global_idx, table, [sa.text(name_expr)], unique=True,
            postgresql_where=sa.text("olt_id IS NULL"))


def upgrade() -> None:
    _recreate(_NAME)


def downgrade() -> None:
    # Kembali ke lower(): bisa gagal bila sesudah upgrade lahir
    # pasangan yang hanya beda lipatan non-ASCII (K/k).
    _recreate("lower(name)")
