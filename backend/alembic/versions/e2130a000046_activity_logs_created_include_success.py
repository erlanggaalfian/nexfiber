"""Indeks log terbaru menjadi penutup filter Hasil halaman Logs.

Putaran 243 E: CTE halaman /api/logs memilih (id, created_at)
terurut created_at DESC berhenti di LIMIT, dan filter Hasil
Sukses/Gagal menyaring kolom success pada himpunan yang sama.
Untuk cakupan Superadmin (tanpa saringan olt/user) dan halaman
bawaan berfilter Hasil, sapuan itu berjalan di
ix_activity_logs_created (created_at, id) INCLUDE (olt_id,
user_id): success tidak ada di indeks, jadi tiap baris
kandidat membayar heap fetch untuk menilai saringannya
sebelum LIMIT bisa berhenti. Filter Gagal paling mahal:
baris gagal jarang, sehingga sapuan berjalan jauh melewati
baris sukses yang semuanya tetap disentuh heap-nya.
INCLUDE success membuat CTE halaman itu index-only, sama
seperti indeks saudara ix_activity_logs_olt_created /
_user_created / _action_created / _category_created yang
sudah membawa success sejak migrasi e2130a000015/e2130a000016
untuk saringan halaman yang sama; indeks ini satu-satunya
yang tertinggal. INCLUDE tidak ikut urutan, jadi konsumen
lama (dashboard 10 aktivitas terbaru, halaman Logs tanpa
filter Hasil) tidak berubah semantiknya. success tidak
pernah berubah sesudah insert, jadi pemeliharaan indeks
tidak bertambah berarti. Indeks dibuat ulang karena INCLUDE
tidak bisa ditambah ke indeks yang sudah ada (pola
e2130a000043); pada tabel terpartisi Postgres menyebarkannya
ke tiap partisi.

Revision ID: e2130a000046
Revises: e2130a000045
Create Date: 2026-12-09
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000046"
down_revision: Union[str, None] = "e2130a000045"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_index("ix_activity_logs_created", table_name="activity_logs")
    op.create_index(
        "ix_activity_logs_created", "activity_logs", ["created_at", "id"],
        postgresql_include=["olt_id", "user_id", "success"])


def downgrade() -> None:
    op.drop_index("ix_activity_logs_created", table_name="activity_logs")
    op.create_index(
        "ix_activity_logs_created", "activity_logs", ["created_at", "id"],
        postgresql_include=["olt_id", "user_id"])
