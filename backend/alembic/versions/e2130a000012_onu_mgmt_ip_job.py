"""job onu_mgmt_ip: IP Manajemen diantrekan, bukan sinkron di HTTP

Revision ID: e2130a000012
Revises: e2130a000011
"""
from alembic import op

revision = "e2130a000012"
down_revision = "e2130a000011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'onu_mgmt_ip'")


def downgrade() -> None:
    # Nilai enum Postgres tidak bisa dihapus; job onu_mgmt_ip yang
    # tersisa menjadi tidak dikenal sesudah downgrade kode.
    pass
