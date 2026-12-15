"""Putaran 548 (rotasi A/B API + lapisan data).

GET daftar ACL remote dan profil VoIP dengan olt_id eksplisit
memprobe keberadaan/scope OLT dalam statement scalar terpisah
(_validate_list_olt), lalu membaca halaman+total dalam statement
CTE berikutnya, tanpa snapshot baca bersama (beda daftar pool IP
yang bersnapshot). OLT yang dihapus atau dicabut aksesnya di
antara probe dan halaman tetap menyajikan halamannya, termasuk
baris global, dengan 200 bukan 404. Gerbang kini ikut statement
halaman bersama _master_page_with_total sebagai kolom EXISTS
ter-scope di baris pembawa total (pola speed-profiles putaran
547), jadi ketiga daftar master network menilai gerbang dan
halaman dari snapshot yang sama dalam satu statement. Kontrak
tidak berubah: olt_id hantu/di luar scope/ter-soft-delete 404,
bentuk id rusak 422 sebelum query apa pun.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.services import network_master_service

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
        return [row[:-1] if len(row) == 3 else row
                for row in self._rows]


def _sql(db, idx=0):
    return str(db.statements[idx].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


def _acl():
    return SimpleNamespace(
        id=11, name="Acl-A", cidr="192.0.2.0/24", purpose="wan",
        olt_id=5, note=None)


def _voip():
    return SimpleNamespace(
        id=12, name="Voip-A", sip_server="sip.example", sip_port=5060,
        codecs=["G.711"], olt_id=5, is_default=False, note=None)


@pytest.mark.asyncio
async def test_daftar_acl_ber_olt_satu_statement():
    db = _Db([(_acl(), 1, True)])
    rows, total = await network_master_service.list_acls_page(
        db, _ADMIN, 5, limit=10, offset=0)
    assert total == 1
    assert [r.id for r in rows] == [11]
    assert len(db.statements) == 1
    sql = _sql(db)
    assert "EXISTS" in sql
    # Gerbang menilai OLT yang sama belum ter-soft-delete di
    # statement yang sama (CTE halaman, CTE total, gerbang).
    assert sql.count("olts.deleted_at IS NULL") >= 3
    # Scope Admin (pemilik/akses bersama) ikut gerbang.
    assert "olt_access" in sql
    assert "owner_id" in sql


@pytest.mark.asyncio
async def test_daftar_acl_olt_hantu_404_satu_statement():
    # Ekor paginasi kosong tetap membawa putusan gerbang: baris
    # global yang cocok tidak mengubah 404 menjadi 200.
    db = _Db([(None, 7, False)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await network_master_service.list_acls_page(
            db, _SUPER, 5, limit=10, offset=50)
    assert len(db.statements) == 1
    assert "EXISTS" in _sql(db)


@pytest.mark.asyncio
async def test_daftar_voip_ber_olt_satu_statement_dan_404():
    db = _Db([(_voip(), 1, True)])
    rows, total = await network_master_service.list_voip_profiles_page(
        db, _ADMIN, 5, limit=10, offset=0)
    assert total == 1
    assert [r.id for r in rows] == [12]
    assert len(db.statements) == 1
    assert "EXISTS" in _sql(db)

    db = _Db([(None, 3, False)])
    with pytest.raises(NotFoundError, match="OLT not found"):
        await network_master_service.list_voip_profiles_page(
            db, _SUPER, 5, limit=10, offset=50)
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_daftar_acl_ekor_kosong_gerbang_lolos():
    db = _Db([(None, 7, True)])
    rows, total = await network_master_service.list_acls_page(
        db, _SUPER, 5, limit=10, offset=50)
    assert rows == [] and total == 7
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_daftar_acl_tanpa_olt_tanpa_gerbang_exists():
    db = _Db([(None, 0)])
    rows, total = await network_master_service.list_acls_page(
        db, _SUPER, None)
    assert rows == [] and total == 0
    assert len(db.statements) == 1
    assert "EXISTS" not in _sql(db)


@pytest.mark.asyncio
async def test_daftar_master_galat_bentuk_sebelum_query():
    for fn in (network_master_service.list_acls_page,
               network_master_service.list_voip_profiles_page):
        db = _Db([])
        with pytest.raises(ValidationAppError):
            await fn(db, _SUPER, True)
        assert db.statements == []
