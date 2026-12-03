"""Identitas splitter: kode sama label berbeda adalah master terpisah.

Audit lapisan data 2026-12-03 putaran ketiga: unik (olt_id, code)
bertentangan dengan keputusan pemilik 2026-12-02 bahwa label berbeda
penuh dengan kode sama tetap master terpisah. Pelanggan baru dengan
`odb_WNG-01B0102-Timur` saat `WNG-01B0102-Barat` sudah ada membuat
get_or_create_splitter menabrak unik, IntegrityError naik, dan job
sinkron OLT itu gagal tiap siklus sampai nama di perangkat diganti.

Unik baru (olt_id, code, nama ternormalisasi): label yang sama (varian
huruf besar/kecil dan `_` vs spasi) tetap satu master dan balapan
insert bersamaan tetap tertangkap unik, label berbeda penuh menjadi
master terpisah sesuai keputusan. Indeks lama lebih ketat, jadi data
yang ada tidak mungkin melanggar indeks baru.

Revision ID: c8d9e0f1a2b3
Revises: a6b7c8d9e0f1
Create Date: 2026-12-03
"""

from typing import Sequence, Union

from alembic import op

revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, None] = "a6b7c8d9e0f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_splitter_olt_code")
    op.execute(
        "CREATE UNIQUE INDEX uq_splitter_olt_code_name ON splitters "
        "(olt_id, code, lower(regexp_replace(name, '[_[:space:]]+', ' ', 'g')))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_splitter_olt_code_name")
    op.execute(
        "CREATE UNIQUE INDEX uq_splitter_olt_code ON splitters (olt_id, code)"
    )
