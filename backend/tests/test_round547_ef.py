"""Putaran 547 (rotasi E kinerja jalur panas + F tes).

GET /api/speed-profiles?olt_id=<id> (Settings Speed Profile dan
dropdown Authorize per OLT) membayar dua statement baca berurutan
per muat: probe keberadaan/scope OLT eksplisit
(_list_profiles_scope -> olt_repo.exists_active), lalu statement
CTE halaman+total yang sudah men-join tabel olts yang sama untuk
nama OLT dan saringan zombie. Tanpa snapshot baca bersama,
keduanya membaca snapshot berbeda: OLT yang dihapus atau dicabut
aksesnya di antara probe dan halaman tetap menyajikan halamannya
(termasuk profil global) dengan 200, bukan 404. Gerbang kini ikut
statement halaman sebagai kolom EXISTS ter-scope di ekor baris
pembawa total (CTE total selalu menghasilkan minimal satu baris,
jadi ekor paginasi kosong pun membawa putusan gerbang), pola
daftar job putaran 543. Kontrak tidak berubah: olt_id hantu/di
luar scope/ter-soft-delete 404, bentuk id rusak dan
include_inactive asing 422 sebelum query apa pun.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.services import speed_profile_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


class _Db:
    """Fake sesi: scalar menjawab probe gerbang bentuk lama
    (ditemukan) dan execute menjawab bentuk baris lama tanpa
    kolom gerbang, supaya kegagalan sebelum perbaikan adalah
    jumlah statement/putusan 404, bukan bentuk baris meledak."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def scalar(self, stmt):
        self.statements.append(stmt)
        return 5

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        if "olt_filter_ok" in sql:
            return list(self._rows)
        return [row[:-1] for row in self._rows]


def _sql(db, idx=0):
    return str(db.statements[idx].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _profile():
    return SimpleNamespace(
        id=11, name="10M", direction="download", speed_kbps=10240,
        olt_id=5, vlan_db_id=None, device_profile_id=None,
        description=None, is_active=True)


@pytest.mark.asyncio
async def test_daftar_profil_ber_olt_satu_statement():
    db = _Db([(_profile(), "OLT-A", None, None, 3, 1, True)])
    rows, total = await speed_profile_service.list_profiles_page(
        db, 5, _ADMIN, limit=10, offset=0)
    assert total == 1
    assert [r.id for r in rows] == [11]
    assert rows[0].olt_name == "OLT-A"
    assert rows[0].onu_count == 3
    # Satu statement: CTE halaman+total sekaligus gerbang EXISTS
    # OLT eksplisit, bukan probe exists_active terpisah sebelumnya.
    assert len(db.statements) == 1
    sql = _sql(db)
    assert "EXISTS" in sql
    # Gerbang menilai OLT yang sama belum ter-soft-delete di
    # statement yang sama (kemunculan ketiga olts.deleted_at:
    # CTE halaman, CTE total, gerbang), bukan probe snapshot lain.
    assert sql.count("olts.deleted_at IS NULL") >= 3
    # Scope Admin (pemilik/akses bersama) ikut gerbang, bukan
    # hanya saringan halaman profilnya.
    assert "olt_access" in sql
    assert "owner_id" in sql


@pytest.mark.asyncio
async def test_daftar_profil_olt_hantu_404_satu_statement():
    # Ekor paginasi kosong tetap membawa putusan gerbang: profil
    # global yang cocok tidak boleh mengubah 404 menjadi 200.
    db = _Db([(None, None, None, None, 0, 7, False)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await speed_profile_service.list_profiles_page(
            db, 5, _SUPER, limit=10, offset=50)
    assert len(db.statements) == 1
    assert "EXISTS" in _sql(db)


@pytest.mark.asyncio
async def test_daftar_profil_ekor_kosong_gerbang_lolos():
    db = _Db([(None, None, None, None, 0, 7, True)])
    rows, total = await speed_profile_service.list_profiles_page(
        db, 5, _SUPER, limit=10, offset=50)
    assert rows == [] and total == 7
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_daftar_profil_tanpa_olt_tanpa_gerbang_exists():
    db = _Db([(None, None, None, None, 0, 0, True)])
    rows, total = await speed_profile_service.list_profiles_page(
        db, None, _SUPER)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    assert "EXISTS" not in _sql(db)


@pytest.mark.asyncio
async def test_daftar_profil_galat_bentuk_sebelum_query():
    # Bentuk olt_id rusak dan include_inactive asing tetap 422
    # tanpa statement apa pun, urutan galat lama.
    db = _Db([])
    with pytest.raises(ValidationAppError):
        await speed_profile_service.list_profiles_page(db, True, _SUPER)
    assert db.statements == []

    db = _Db([])
    user = SimpleNamespace(id=3, role="user", admin_id=1)
    with pytest.raises(ValidationAppError, match="include_inactive"):
        await speed_profile_service.list_profiles_page(
            db, 5, user, include_inactive=True)
    assert db.statements == []
