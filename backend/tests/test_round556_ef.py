"""Putaran 556 (rotasi E kinerja jalur panas + F tes).

GET /api/onu-types (Settings Types dan dropdown Authorize)
membayar statement halaman+total CTE, lalu statement GROUP BY
preset_count terpisah, dan di Postgres nyata snapshot REPEATABLE
READ (rollback + SET TRANSACTION) hanya untuk menyelaraskan
keduanya. GET /api/onu-types/{id} membayar dua statement yang
sama tanpa snapshot, jadi preset yang dibuat/dihapus di antaranya
membuat preset_count menilai saat lain dari onu_count-nya.
preset_count kini ikut statement baris tipe sebagai LEFT JOIN
agregat preset ter-scope pemilik (dibatasi id halaman / id tipe),
jadi daftar cukup satu statement tanpa snapshot dan detail satu
statement. Kontrak tidak berubah: preset_count Admin hanya preset
pemiliknya, Superadmin global, ekor paginasi kosong tetap
membawa total.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.services import master_data_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


def _type():
    return SimpleNamespace(
        id=7, pon_type="gpon", name="F609", eth_ports=4, wifi_ssids=2,
        voip_ports=1, catv=False, capability="bridging_routing",
        allow_custom_profiles=False, is_active=True)


class _Db:
    """Fake sesi: statement berlabel preset_count menjawab bentuk
    baris baru (tipe, onu_count, preset_count, total); bentuk lama
    menjawab halaman tanpa preset_count lalu GROUP BY preset
    terpisah, supaya kegagalan sebelum perbaikan adalah jumlah
    statement, bukan bentuk baris meledak."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        if "preset_count" in sql:
            return _Result(self._rows)
        if "group by onu_presets.onu_type_id" in sql:
            return _Result([(7, 2)])
        # Halaman lama: (tipe, onu_count, total) / detail lama
        # (tipe, onu_count).
        return _Result([row[:2] + row[3:] if len(row) == 4 else row[:2]
                        for row in self._rows])


class _Result(list):
    def first(self):
        return self[0] if self else None


def _sql(db, index=0):
    return str(db.statements[index].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_daftar_tipe_onu_preset_count_satu_statement():
    db = _Db([(_type(), 3, 2, 1)])
    rows, total = await master_data_service.list_onu_types_page(
        db, None, False, _ADMIN, limit=10, offset=0)
    assert total == 1
    assert [(r.id, r.onu_count, r.preset_count) for r in rows] == [(7, 3, 2)]
    # Satu statement: halaman+total+preset_count sekaligus, bukan
    # GROUP BY preset terpisah sesudahnya.
    assert len(db.statements) == 1
    sql = _sql(db)
    assert "preset_count" in sql
    # Scope pemilik Admin ikut agregat preset, bukan global.
    assert "onu_presets.owner_id = 2" in sql
    # Agregat preset dibatasi id halaman, bukan seluruh katalog.
    assert "JOIN page" in sql or "join page" in sql.lower()


@pytest.mark.asyncio
async def test_daftar_tipe_onu_superadmin_preset_global():
    db = _Db([(_type(), 3, 5, 1)])
    rows, total = await master_data_service.list_onu_types_page(
        db, None, False, _SUPER, limit=10, offset=0)
    assert total == 1
    assert rows[0].preset_count == 5
    assert len(db.statements) == 1
    assert "onu_presets.owner_id" not in _sql(db)


@pytest.mark.asyncio
async def test_daftar_tipe_onu_ekor_kosong_total_jujur():
    db = _Db([(None, 0, 0, 7)])
    rows, total = await master_data_service.list_onu_types_page(
        db, None, False, _ADMIN, limit=10, offset=50)
    assert rows == [] and total == 7
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_detail_tipe_onu_preset_count_satu_statement():
    db = _Db([(_type(), 3, 2)])
    row = await master_data_service.get_onu_type(db, 7, _ADMIN)
    assert (row.id, row.onu_count, row.preset_count) == (7, 3, 2)
    assert len(db.statements) == 1
    sql = _sql(db)
    assert "preset_count" in sql
    assert "onu_presets.owner_id = 2" in sql
    # Agregat detail dibatasi tipe yang diminta.
    assert "onu_presets.onu_type_id = 7" in sql
