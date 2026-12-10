"""job onu_mode: Mode ONU OMCI diantrekan, bukan sinkron di HTTP

Revision ID: e2130a000014
Revises: e2130a000013
"""
from alembic import op

revision = "e2130a000014"
down_revision = "e2130a000013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'onu_mode'")


def downgrade() -> None:
    # Nilai enum Postgres tidak bisa dihapus; job onu_mode yang
    # tersisa menjadi tidak dikenal sesudah downgrade kode.
    pass
