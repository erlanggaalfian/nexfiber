"""Putaran 477: GET /api/onus/{id}/config-options 500 live
(MissingGreenlet, ONU 7382).

Akar: config_options membaca onu.zone_id sejak putaran 469
(zone terpasang ikut saringan pemilik), tetapi pintu bersama
_onu_and_pon memuat ONU lewat get_scoped_onu_with_pon dengan
load_only(_ACTION_ONU_COLUMNS) yang tidak memuat zone_id.
getattr(onu, "zone_id", None) pada atribut tak termuat di sesi
async memicu lazy-load sinkron dan melempar MissingGreenlet,
bukan mengembalikan default None. Tes lama memakai
SimpleNamespace ber-zone_id sehingga celah ini tidak terlihat.

Perbaikan: Onu.zone_id masuk _ACTION_ONU_COLUMNS.
"""

import pytest
from sqlalchemy.dialects import postgresql

from app.models.onu import Onu
from app.repositories import onu_repo


class _EmptyResult:
    def first(self):
        return None


class _CaptureDb:
    def __init__(self):
        self.stmt = None

    async def execute(self, stmt, *_a, **_k):
        self.stmt = stmt
        return _EmptyResult()


def test_zone_id_termasuk_kolom_aksi():
    assert Onu.zone_id in onu_repo._ACTION_ONU_COLUMNS


@pytest.mark.asyncio
async def test_query_pintu_aksi_memuat_zone_id():
    db = _CaptureDb()
    assert await onu_repo.get_scoped_onu_with_pon(db, 7382, None) is None
    sql = str(db.stmt.compile(dialect=postgresql.dialect()))
    assert "onus.zone_id" in sql
