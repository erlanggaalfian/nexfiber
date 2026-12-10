"""Check constraint state PON tertutup.

Revision ID: e2130a000041
Revises: e2130a000040

pon_ports.admin_state/oper_state adalah String(20) bebas: semua
penulis hanya menulis enabled/disabled dan up/down (terverifikasi
produksi 2026-12-09: admin NULL/enabled, oper NULL/up/down), tetapi
DB tidak menegakkannya, jadi nilai asing dari driver masa depan
atau suntingan manual tersimpan lalu tampil mentah di UI yang tidak
mengenalnya (putaran 211). Saringan himpunan sah di
_refresh_pon_oper_states menutup jalur tulis sinkron; constraint
ini penjaga DB-nya.
"""

from alembic import op

revision: str = "e2130a000041"
down_revision: str | None = "e2130a000040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_pon_ports_admin_state", "pon_ports",
        "admin_state IS NULL OR admin_state IN ('enabled', 'disabled')")
    op.create_check_constraint(
        "ck_pon_ports_oper_state", "pon_ports",
        "oper_state IS NULL OR oper_state IN ('up', 'down')")


def downgrade() -> None:
    op.drop_constraint("ck_pon_ports_oper_state", "pon_ports", type_="check")
    op.drop_constraint("ck_pon_ports_admin_state", "pon_ports", type_="check")
