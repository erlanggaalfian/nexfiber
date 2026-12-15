"""Indeks unik ember splitter tanpa code dan tanpa zone (290 B1).

Splitter auto-provision sinkron dengan code NULL dan zone_id
NULL sebelumnya tidak punya kunci identitas advisory maupun
indeks unik: uq_splitter_olt_code_name mengecualikan code
NULL dan uq_splitter_zone_name_manual mensyaratkan zone
terisi. Dua job sinkron bersamaan untuk OLT yang sama
sama-sama lolos _find lalu sama-sama insert, sehingga satu
ODP fisik menjadi dua baris master dan ONU terbelah ke
keduanya.

Indeks baru menutup ember (coalesce(olt_id, 0), nama
ternormalisasi) WHERE code IS NULL AND zone_id IS NULL,
cermin kunci advisory _splitter_identity_keys dan cek
_check_splitter_name_unique pada putaran yang sama.

Duplikat warisan digabung dulu ke baris ber-id terkecil
(preferensi _find sinkron): ONU/preset/anak dialihkan,
port ONU aktif yang bentrok pada baris gabungan dikosongkan
untuk baris duplikat (klaim port ganda atas satu port fisik
memang salah satu yang keliru; operator memasang ulang
lewat guard kapasitas), lalu baris duplikat dihapus.
Kapasitas baris penampung bisa terlampaui sesudah gabung —
keadaan itu sudah korup sebelum migrasi dan guard layanan
menolak penambahan berikutnya sampai operator merapikan.

Revision ID: e2130a000062
Revises: e2130a000061
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "e2130a000062"
down_revision: Union[str, None] = "e2130a000061"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_MAP_CTE = """
WITH norm AS (
    SELECT id, coalesce(olt_id, 0) AS bucket,
           lower(regexp_replace(name, '[-_[:space:]]+', ' ', 'g')) AS key
    FROM splitters
    WHERE code IS NULL AND zone_id IS NULL
),
keepers AS (
    SELECT bucket, key, min(id) AS keep_id
    FROM norm GROUP BY bucket, key
),
dups AS (
    SELECT n.id AS dup_id, k.keep_id
    FROM norm n
    JOIN keepers k ON k.bucket = n.bucket AND k.key = n.key
    WHERE n.id <> k.keep_id
)
"""


def upgrade() -> None:
    # Port aktif yang bentrok sesudah gabung: baris penampung
    # mempertahankan portnya, klaim duplikat dikosongkan.
    op.execute(text(_MAP_CTE + """
        , ranked AS (
            SELECT o.id,
                   row_number() OVER (
                       PARTITION BY coalesce(d.keep_id, o.splitter_id),
                                    o.splitter_port
                       ORDER BY (d.dup_id IS NOT NULL), o.id) AS rn
            FROM onus o
            LEFT JOIN dups d ON d.dup_id = o.splitter_id
            WHERE o.deleted_at IS NULL AND o.splitter_port IS NOT NULL
              AND (d.dup_id IS NOT NULL
                   OR o.splitter_id IN (SELECT keep_id FROM dups))
        )
        UPDATE onus SET splitter_port = NULL
        WHERE id IN (SELECT id FROM ranked WHERE rn > 1)
    """))
    op.execute(text(_MAP_CTE + """
        UPDATE onus o SET splitter_id = d.keep_id
        FROM dups d WHERE o.splitter_id = d.dup_id
    """))
    op.execute(text(_MAP_CTE + """
        UPDATE onu_presets p SET splitter_id = d.keep_id
        FROM dups d WHERE p.splitter_id = d.dup_id
    """))
    # Anak duplikat dialihkan; baris penampung yang kebetulan
    # anak duplikatnya sendiri tidak boleh menjadi induknya
    # sendiri, jadi parent-nya dikosongkan.
    op.execute(text(_MAP_CTE + """
        UPDATE splitters s
        SET parent_id = CASE WHEN d.keep_id = s.id THEN NULL
                             ELSE d.keep_id END
        FROM dups d WHERE s.parent_id = d.dup_id
    """))
    op.execute(text(_MAP_CTE + """
        DELETE FROM splitters WHERE id IN (SELECT dup_id FROM dups)
    """))
    op.create_index(
        "uq_splitter_nz_name", "splitters",
        [text("coalesce(olt_id, 0)"),
         text("lower(regexp_replace(name, '[-_[:space:]]+', ' ', 'g'))")],
        unique=True,
        postgresql_where=text("code IS NULL AND zone_id IS NULL"))


def downgrade() -> None:
    op.drop_index("uq_splitter_nz_name", table_name="splitters")
