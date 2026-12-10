"""Indeks parsial onus.tr069_profile_id.

FK SET NULL tanpa indeks membuat penjaga hapus profil dan
penghapusan profil sendiri memindai seluruh tabel onus; FK
sekelasnya (zone, tipe, VLAN, preset, profil kecepatan) sudah
punya indeks parsial baris aktif yang sama.

Revision ID: e2130a000011
Revises: e2130a000010
Create Date: 2026-12-04
"""
from alembic import op
import sqlalchemy as sa

revision = "e2130a000011"
down_revision = "e2130a000010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_onus_tr069_profile_active", "onus", ["tr069_profile_id"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_onus_tr069_profile_active", table_name="onus")
