"""Putaran 550 (rotasi E kinerja jalur panas + F tes).

GET /api/splitters?zone_id=<id> (Settings Splitters dan dropdown
Authorize per zone) membayar dua statement baca berurutan per
muat: probe entitas Zone penuh (_splitter_zone_filter ->
_zone_for_write lock=None -> db.get), lalu statement CTE
halaman+total repo yang sudah men-join tabel zones yang sama
untuk nama zone dan saringan pemilik. Daftar splitter tidak
bersnapshot baca bersama, jadi zone yang dihapus atau berpindah
pemilik di antara probe dan halaman tetap menyajikan halamannya
dengan 200, bukan 404. Gerbang kini ikut statement halaman
sebagai kolom EXISTS ter-scope pemilik di baris pembawa total
(pola speed-profiles putaran 547 dan ACL/VoIP putaran 548), jadi
putusan gerbang dan halaman dinilai dari snapshot yang sama
dalam satu statement. Kontrak tidak berubah: zone_id hantu/di
luar scope pemilik 404 dengan pesan yang sama, bentuk id rusak
422 sebelum query apa pun, id string digit tetap kanonis.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.services import master_data_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


class _Db:
    """Fake sesi: get menjawab probe gerbang bentuk lama
    (zone ditemukan milik pemanggil) dan execute menjawab bentuk
    baris lama tanpa kolom gerbang, supaya kegagalan sebelum
    perbaikan adalah jumlah statement/putusan 404, bukan bentuk
    baris meledak."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def get(self, _model, pk):
        self.statements.append(("get", pk))
        return SimpleNamespace(id=pk, owner_id=2)

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        if "zone_filter_ok" in sql:
            return list(self._rows)
        return [row[:-1] if len(row) == 6 else row
                for row in self._rows]


def _sql(db):
    stmt = [s for s in db.statements if not isinstance(s, tuple)][0]
    return str(stmt.compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _splitter():
    return SimpleNamespace(
        id=11, code=None, name="SP-1", type="1:8", ratio="1:8",
        capacity=8, zone_id=5, parent_id=None, olt_id=None,
        pon_port_id=None, location=None, latitude=None,
        longitude=None, insertion_loss_db=None, notes=None)


@pytest.mark.asyncio
async def test_daftar_splitter_ber_zone_satu_statement():
    db = _Db([(_splitter(), "Zone-A", None, 3, 1, True)])
    # Id string digit pemanggil non-router tetap kanonis (151).
    rows, total = await master_data_service.list_splitters_page(
        db, _ADMIN, None, "5", limit=10, offset=0)
    assert total == 1
    assert [r.id for r in rows] == [11]
    assert rows[0].zone_name == "Zone-A"
    assert rows[0].onu_count == 3
    # Satu statement: CTE halaman+total sekaligus gerbang EXISTS
    # zone eksplisit, bukan probe db.get(Zone) terpisah sebelumnya.
    assert len(db.statements) == 1
    sql = _sql(db)
    assert "EXISTS" in sql
    # Gerbang memakai alias zone sendiri, bukan berkorelasi ke
    # join zones tampilan yang NULL pada ekor paginasi kosong.
    assert "gate_zone" in sql
    # Scope pemilik Admin ikut gerbang, bukan hanya saringan
    # halaman splitternya.
    assert "gate_zone.owner_id = 2" in sql
    assert "splitters.zone_id = 5" in sql


@pytest.mark.asyncio
async def test_daftar_splitter_zone_hantu_404_satu_statement():
    # Ekor paginasi kosong tetap membawa putusan gerbang: total
    # yang cocok tidak mengubah 404 menjadi 200.
    db = _Db([(None, None, None, 0, 7, False)])
    with pytest.raises(NotFoundError, match="Zone 5 not found"):
        await master_data_service.list_splitters_page(
            db, _SUPER, None, 5, limit=10, offset=50)
    assert len(db.statements) == 1
    assert "EXISTS" in _sql(db)


@pytest.mark.asyncio
async def test_daftar_splitter_ekor_kosong_gerbang_lolos():
    db = _Db([(None, None, None, 0, 7, True)])
    rows, total = await master_data_service.list_splitters_page(
        db, _SUPER, None, 5, limit=10, offset=50)
    assert rows == [] and total == 7
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_daftar_splitter_tanpa_zone_tanpa_gerbang_exists():
    db = _Db([(None, None, None, 0, 0)])
    rows, total = await master_data_service.list_splitters_page(
        db, _SUPER, None, None)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    assert "EXISTS" not in _sql(db)


@pytest.mark.asyncio
async def test_daftar_splitter_galat_bentuk_sebelum_query():
    db = _Db([])
    with pytest.raises(ValidationAppError):
        await master_data_service.list_splitters_page(
            db, _SUPER, None, True)
    assert db.statements == []
