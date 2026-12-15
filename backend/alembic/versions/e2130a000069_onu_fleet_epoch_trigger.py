"""Epoch mutasi armada ONU lintas proses (329 B329-1).

Cache larik armada Graph Data (`_fleet_arrays`) ber-TTL 30
detik per proses: ONU yang dibuat/dihapus proses lain
(authorize di API, delete_onu/auto-delete sync/hapus OLT di
worker) tidak terlihat proses API sampai TTL habis, sehingga
penyebut armada seri (onu_total dan lantai cakupan bucket)
bisa basi 30 detik sesudah mutasi commit.

Trigger statement-level ini menaikkan baris settings
`onu_fleet_epoch` dalam transaksi mutasi yang sama pada
INSERT, DELETE, dan UPDATE kolom created_at/deleted_at
tabel onus — tepat kolom yang dibaca _fleet_arrays, jadi
UPDATE status/optik sinkronisasi rutin tidak ikut
membatalkan cache. Satu statement menaikkan epoch sekali
walau menyentuh ribuan baris (soft_delete_onus, batch
auto-delete sync). Proses pembaca memvalidasi epoch
sebelum memakai hit cache; kenaikan hanya terlihat sesudah
transaksi mutasi commit, bersama mutasinya.

Revision ID: e2130a000069
Revises: e2130a000068
Create Date: 2026-12-12
"""
from typing import Sequence, Union

from alembic import op

revision: str = "e2130a000069"
down_revision: Union[str, None] = "e2130a000068"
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
            'epoch', COALESCE((settings.value->>'epoch')::bigint, 0) + 1),
        updated_at = now();
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""

_TRIGGER_SQL = """
CREATE TRIGGER trg_onus_fleet_epoch
AFTER INSERT OR DELETE OR UPDATE OF created_at, deleted_at ON onus
FOR EACH STATEMENT EXECUTE FUNCTION bump_onu_fleet_epoch()
"""


def upgrade() -> None:
    op.execute(_FUNCTION_SQL)
    op.execute(_TRIGGER_SQL)


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_onus_fleet_epoch ON onus")
    op.execute("DROP FUNCTION IF EXISTS bump_onu_fleet_epoch()")
