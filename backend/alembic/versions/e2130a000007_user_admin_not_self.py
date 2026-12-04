"""User tidak boleh menjadi Admin induk dirinya sendiri.

Demote Admin ke user dengan admin_id menunjuk dirinya sendiri lolos
cek induk lama (baris target masih Admin aktif saat dibaca), lalu
scope peran user (owner = admin_id) mempertahankan akses bersama masa
Admin dan count_children menghitung dirinya sebagai anak sehingga
akun tidak bisa dinonaktifkan/dihapus. Service kini menolaknya;
constraint ini penjaga terakhir di DB.

Revision ID: e2130a000007
Revises: e2130a000006
Create Date: 2026-12-04
"""

from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000007"
down_revision: Union[str, None] = "e2130a000006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_check_constraint(
        "ck_users_admin_not_self", "users",
        "admin_id IS NULL OR admin_id <> id")


def downgrade() -> None:
    op.drop_constraint("ck_users_admin_not_self", "users", type_="check")
