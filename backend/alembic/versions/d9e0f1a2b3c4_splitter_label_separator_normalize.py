"""Normalisasi label splitter menyamakan pemisah `-`, `_`, dan spasi.

Migrasi c8d9e0f1a2b3 menormalisasi `_` dan spasi saja, padahal label
perangkat memisahkan kode dan label dengan `-` atau `_` bergantian
(`WNG-01B0102-Barat` vs `WNG-01B0102_barat` adalah ODP yang sama
menurut split_odp_name). Indeks yang lebih longgar dari aplikasi
membiarkan dua master untuk ODP yang sama; indeks yang lebih ketat
dari _find menolak insert yang tidak bisa ditemukan ulang. Ekspresi
ini menyamakan ketiganya, sama dengan _same_odp_label.

Revision ID: d9e0f1a2b3c4
Revises: c8d9e0f1a2b3
Create Date: 2026-12-03
"""

from typing import Sequence, Union

from alembic import op

revision: str = "d9e0f1a2b3c4"
down_revision: Union[str, None] = "c8d9e0f1a2b3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_splitter_olt_code_name")
    op.execute(
        "CREATE UNIQUE INDEX uq_splitter_olt_code_name ON splitters "
        "(olt_id, code, lower(regexp_replace(name, '[-_[:space:]]+', ' ', 'g')))"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_splitter_olt_code_name")
    op.execute(
        "CREATE UNIQUE INDEX uq_splitter_olt_code_name ON splitters "
        "(olt_id, code, lower(regexp_replace(name, '[_[:space:]]+', ' ', 'g')))"
    )
