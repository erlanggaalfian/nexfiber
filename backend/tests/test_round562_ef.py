"""Putaran 562 (rotasi E kinerja + F tes).

Baca-balik detail speed profile (list_one, dipakai respons
create/update) membayar sampai tiga statement baca berurutan
tanpa snapshot baca bersama: db.get profil (_get), probe
exists_active_share OLT (_check_refs), lalu _row_for (nama OLT,
VLAN, onu_count). Profil yang dipindah ke OLT di luar scope,
OLT-nya dihapus, atau profilnya diubah di antara gerbang dan
_row_for tetap disajikan dari field basi gerbang pertama dengan
hitungan saat lain; _row_for hanya menilai keberadaan baris,
bukan scope/keaktifan OLT lagi. Kini baris profil, gerbang
OLT aktif ter-scope, nama OLT/VLAN, dan onu_count ter-scope
satu statement: satu statement adalah snapshotnya sendiri.
Semantik lama dipertahankan: profil nonaktif tetap tampil,
profil global tampil ke semua, profil hilang 404 "Speed
profile", OLT terhapus/di luar scope 404 "OLT".
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import speed_profile_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


def _profile(**kw):
    base = dict(id=9, name="10M", direction="download",
                speed_kbps=10000, olt_id=3, vlan_db_id=7,
                device_profile_id=None, description=None,
                is_active=False)
    base.update(kw)
    return SimpleNamespace(**base)


class _Result(list):
    def first(self):
        return self[0] if self else None


class _Db:
    """Fake sesi: statement gabungan baru (gerbang olts.deleted_at
    ikut statement baris) menjawab baris bentuk baru; bentuk lama
    menjawab db.get + probe scalar + baris _row_for, supaya
    kegagalan sebelum perbaikan adalah jumlah statement dan
    gerbang yang tidak dinilai ulang, bukan bentuk baris."""

    def __init__(self, row):
        self._row = row
        self.calls = []
        self.statements = []

    async def get(self, _model, _id):
        self.calls.append("get")
        return self._row[0] if self._row else None

    async def scalar(self, stmt):
        self.calls.append("scalar")
        self.statements.append(stmt)
        return 3

    async def execute(self, stmt):
        self.calls.append("execute")
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        if "olts.deleted_at" in sql:
            return _Result([self._row] if self._row else [])
        # _row_for lama: (olt_name, vlan_id, vlan_name, count).
        if self._row is None:
            return _Result([])
        return _Result([self._row[1:5]])


def _sql(db):
    return str(db.statements[-1].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_list_one_satu_statement_ter_scope():
    profile = _profile()
    db = _Db((profile, "OLT A", 200, "NET", 4, True))
    row = await speed_profile_service.list_one(db, 9, _ADMIN)
    assert (row.id, row.olt_name, row.vlan_id, row.vlan_name,
            row.onu_count, row.is_active) == \
        (9, "OLT A", 200, "NET", 4, False)
    assert db.calls == ["execute"], db.calls
    sql = _sql(db)
    # Gerbang OLT aktif + scope dan hitungan kedua kolom arah
    # (direction asing menghitung keduanya, 306 B1) ikut
    # statement yang sama; profil nonaktif tidak disaring.
    assert "olts.deleted_at IS NULL" in sql
    assert "download_speed_profile_id" in sql
    assert "upload_speed_profile_id" in sql
    assert "is_active IS true" not in sql.lower()


@pytest.mark.asyncio
async def test_list_one_gerbang_olt_gagal_404_olt():
    db = _Db((_profile(), "OLT A", 200, "NET", 4, False))
    with pytest.raises(NotFoundError, match="OLT 3 not found"):
        await speed_profile_service.list_one(db, 9, _ADMIN)
    assert db.calls == ["execute"], db.calls


@pytest.mark.asyncio
async def test_list_one_profil_hilang_404_profil():
    db = _Db(None)
    with pytest.raises(NotFoundError,
                       match="Speed profile 9 not found"):
        await speed_profile_service.list_one(db, 9, _SUPER)
    assert db.calls == ["execute"], db.calls


@pytest.mark.asyncio
async def test_list_one_global_tanpa_olt():
    profile = _profile(olt_id=None, vlan_db_id=None,
                       direction="upload", is_active=True)
    db = _Db((profile, None, None, None, 2, True))
    row = await speed_profile_service.list_one(db, 9, _ADMIN)
    assert (row.olt_id, row.olt_name, row.onu_count) == (None, None, 2)
    assert db.calls == ["execute"], db.calls
