"""Indeks parsial genieacs_device_id pada onus.

Putaran 265 B: penjaga cleanup ACS (putaran 263 C1) menanyakan
ONU hidup pemakai satu genieacs_device_id dua kali per job
cleanup, dan kolom itu tidak berindeks sehingga tiap job
memindai seluruh tabel onus termasuk baris ter-soft-delete.
Indeks parsial pada baris aktif ber-device menjawabnya
index-only; baris tanpa device dan baris terhapus tidak ikut
membesarkan indeks.

Revision ID: e2130a000051
Revises: e2130a000050
Create Date: 2026-12-10
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000051"
down_revision: Union[str, None] = "e2130a000050"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_genieacs_device_active", "onus",
        ["genieacs_device_id"],
        postgresql_where=text(
            "deleted_at IS NULL AND genieacs_device_id IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_onus_genieacs_device_active", table_name="onus")
