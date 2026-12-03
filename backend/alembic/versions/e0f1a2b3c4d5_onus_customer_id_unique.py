"""customer_id unik global ditegakkan constraint DB.

Keunikan global customer_id adalah keputusan produk, tetapi selama ini
hanya dicek aplikasi sebelum tulis (exists_customer_id); dua
authorize/edit bersamaan dengan customer_id sama sama-sama lolos cek
lalu sama-sama tersimpan. Indeks baca ix_onus_customer_id_active
diganti uq_onus_customer_id_active UNIQUE parsial (deleted_at IS NULL
AND customer_id IS NOT NULL): baris soft-delete tidak memblokir
pemakaian ulang, dan indeks unik tetap melayani lookup cek aplikasi.

Migrasi memeriksa duplikat aktif lebih dulu dan gagal dengan pesan
jelas bila ada; operator menyelesaikan duplikatnya manual (produksi
diperkirakan bersih karena cek aplikasi selama ini menjaga).

Revision ID: e0f1a2b3c4d5
Revises: d9e0f1a2b3c4
Create Date: 2026-12-03
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e0f1a2b3c4d5"
down_revision: Union[str, None] = "d9e0f1a2b3c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_WHERE = "deleted_at IS NULL AND customer_id IS NOT NULL"


def _check_duplicates() -> None:
    rows = op.get_bind().execute(sa.text(
        "SELECT customer_id, count(*) AS n FROM onus "
        f"WHERE {_WHERE} GROUP BY customer_id HAVING count(*) > 1 "
        "ORDER BY customer_id LIMIT 20"
    )).fetchall()
    if rows:
        detail = ", ".join(f"{r[0]} ({r[1]} baris)" for r in rows)
        raise RuntimeError(
            "Migrasi uq_onus_customer_id_active dibatalkan: customer_id "
            f"aktif duplikat ditemukan: {detail}. Selesaikan duplikatnya "
            "manual (soft-delete atau ganti customer_id baris yang salah), "
            "lalu jalankan migrasi lagi.")


def upgrade() -> None:
    _check_duplicates()
    with op.get_context().autocommit_block():
        op.drop_index("ix_onus_customer_id_active", table_name="onus",
                      postgresql_concurrently=True, if_exists=True)
        op.create_index("uq_onus_customer_id_active", "onus", ["customer_id"],
                        unique=True, postgresql_concurrently=True,
                        postgresql_where=sa.text(_WHERE))


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.drop_index("uq_onus_customer_id_active", table_name="onus",
                      postgresql_concurrently=True, if_exists=True)
        op.create_index("ix_onus_customer_id_active", "onus", ["customer_id"],
                        postgresql_concurrently=True,
                        postgresql_where=sa.text(_WHERE))
