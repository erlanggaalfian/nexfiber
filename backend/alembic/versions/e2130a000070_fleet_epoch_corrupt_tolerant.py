"""Trigger epoch armada toleran baris epoch rusak (335 B335-1).

Fungsi migrasi 069 meng-cast `(settings.value->>'epoch')::bigint`
polos. Baris settings `onu_fleet_epoch` yang rusak (epoch teks,
float, bool, negatif, atau di atas bigint, mis. dari edit manual
atau rollback) membuat cast itu meledak di dalam trigger,
sehingga seluruh transaksi mutasi ONU (authorize, soft-delete,
auto-delete sync, hapus OLT) ikut rollback hanya karena baris
turunan invalidasi cache. Epoch negatif juga tidak pernah
membatalkan cache: pembaca membacanya 0, bump lama hanya
menaikkannya tetap negatif.

Fungsi baru menilai epoch rusak sebagai 0, sama seperti pembaca
`_setting_epoch`: hanya bilangan bulat non-negatif <=18 digit
yang diteruskan ke cast, sisanya ditulis ulang mulai 1 (tetap
membatalkan cache lama, pembaca melihat 0 -> 1). Trigger-nya
sendiri tidak berubah; hanya badan fungsinya diganti.

Revision ID: e2130a000070
Revises: e2130a000069
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000070"
down_revision: Union[str, None] = "e2130a000069"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FUNCTION_SQL = """
CREATE OR REPLACE FUNCTION bump_onu_fleet_epoch() RETURNS trigger AS $fn$
BEGIN
    INSERT INTO settings (key, value, description, updated_at)
    VALUES ('onu_fleet_epoch', jsonb_build_object('epoch', 1),
            'Epoch mutasi armada ONU lintas proses', now())
    ON CONFLICT (key) DO UPDATE SET
        value = jsonb_build_object(
            'epoch',
            (CASE WHEN jsonb_typeof(settings.value->'epoch') = 'number'
                  AND settings.value->>'epoch' ~ '^[0-9]{1,18}$'
                  THEN (settings.value->>'epoch')::bigint
                  ELSE 0 END) + 1),
        updated_at = now();
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""

_FUNCTION_SQL_069 = """
CREATE OR REPLACE FUNCTION bump_onu_fleet_epoch() RETURNS trigger AS $fn$
BEGIN
    INSERT INTO settings (key, value, description, updated_at)
    VALUES ('onu_fleet_epoch', jsonb_build_object('epoch', 1),
            'Epoch mutasi armada ONU lintas proses', now())
    ON CONFLICT (key) DO UPDATE SET
        value = jsonb_build_object(
            'epoch', COALESCE((settings.value->>'epoch')::bigint, 0) + 1),
        updated_at = now();
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    op.execute(_FUNCTION_SQL)


def downgrade() -> None:
    op.execute(_FUNCTION_SQL_069)
