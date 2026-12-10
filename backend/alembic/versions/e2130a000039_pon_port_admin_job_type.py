"""Job type pon_port_admin: aktif/nonaktif admin port PON.

Hanya menambah nilai ke enum job_type (perintah pemilik
2026-12-09: Port PON bisa enable dan disable).

Revision ID: e2130a000039
Revises: e2130a000038
"""

from collections.abc import Sequence

from alembic import op

revision: str = "e2130a000039"
down_revision: str | None = "e2130a000038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ALTER TYPE ... ADD VALUE tidak bisa di dalam blok transaksi di Postgres < 12;
    # commit dulu supaya aman di semua versi yang didukung.
    op.execute("COMMIT")
    op.execute("ALTER TYPE job_type ADD VALUE IF NOT EXISTS 'pon_port_admin'")


def downgrade() -> None:
    # Postgres tidak mendukung DROP VALUE pada enum. Nilai dibiarkan; job lama yang
    # memakainya tetap bisa dibaca. Downgrade di sini sengaja no-op.
    pass
