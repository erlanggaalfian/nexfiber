"""Putaran 559 (rotasi E kinerja + F tes).

GET /api/splitters/{id} (drawer detail splitter) membayar dua
statement baca berurutan per muat: baris splitter + onu_count
fisik (get_splitter_row), lalu daftar ONU ter-scope
(splitter_onus). Jalur ini tidak memakai snapshot baca bersama,
jadi kedua statement membaca snapshot READ COMMITTED berbeda:
splitter yang dihapus/berpindah pemilik di antaranya tetap
menyajikan daftar ONU-nya dengan 200, dan onu_count bisa menilai
saat lain dari daftar ONU pada respons yang sama. Baris splitter,
hitungan fisik, dan daftar ONU ter-scope kini satu statement:
hitungan fisik dari agregat turunan (tetap global, menggerakkan
bar kapasitas), daftar ONU LEFT JOIN dengan saringan scope di ON
(supaya splitter tanpa ONU dalam scope tetap tampil), urutan
daftar sama (port, serial, id).
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError, ValidationAppError
from app.services import master_data_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


def _splitter():
    return SimpleNamespace(
        id=5, name="ODP-01", code=None, type="odb", ratio="1:8",
        capacity=8, zone_id=3, parent_id=None, olt_id=9,
        pon_port_id=None, location=None, latitude=None,
        longitude=None, insertion_loss_db=None, notes=None)


# Baris bentuk baru: (splitter, zone_name, parent_name, onu_count,
# onu_id, serial, name, customer_name, splitter_port).
_ROWS = [
    (_splitter(), "Zone A", None, 3, 11, "TEST00000011", "A", "Cust A", 1),
    (_splitter(), "Zone A", None, 3, 12, "TEST00000012", "B", "Cust B", 2),
]


class _Result(list):
    def first(self):
        return self[0] if self else None


class _Db:
    """Fake sesi: statement gabungan (memuat splitters + serial ONU)
    menjawab baris bentuk baru; bentuk lama menjawab baris
    splitter lalu daftar ONU terpisah, supaya kegagalan sebelum
    perbaikan adalah jumlah statement, bukan bentuk baris."""

    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        sql = str(stmt.compile(dialect=postgresql.dialect())).lower()
        if "splitters" in sql and "serial_number" in sql:
            return _Result(self._rows)
        if "serial_number" in sql:
            return _Result([
                SimpleNamespace(id=r[4], serial_number=r[5], name=r[6],
                                customer_name=r[7], splitter_port=r[8])
                for r in self._rows if r[4] is not None])
        return _Result([r[:4] for r in self._rows[:1]])


def _sql(db, index=0):
    return str(db.statements[index].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_detail_splitter_satu_statement():
    db = _Db(_ROWS)
    out = await master_data_service.get_splitter(db, 5, _SUPER)
    assert out.id == 5 and out.zone_name == "Zone A"
    # onu_count fisik global (3) tidak sama dengan daftar
    # ter-scope yang tampil (2): keduanya dipertahankan.
    assert out.onu_count == 3
    assert [(o.id, o.serial_number, o.splitter_port)
            for o in out.onus] == [
        (11, "TEST00000011", 1), (12, "TEST00000012", 2)]
    assert len(db.statements) == 1
    sql = _sql(db).lower()
    # Kolom kredensial ONU tidak ikut terbawa daftar detail.
    assert "pppoe_password_enc" not in sql
    assert "port_configs" not in sql


@pytest.mark.asyncio
async def test_detail_splitter_tanpa_onu_tetap_tampil():
    db = _Db([(_splitter(), "Zone A", None, 0,
               None, None, None, None, None)])
    out = await master_data_service.get_splitter(db, 5, _SUPER)
    assert out.onu_count == 0 and out.onus == []
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_detail_splitter_admin_scope_onu_di_on_join():
    db = _Db(_ROWS)
    out = await master_data_service.get_splitter(db, 5, _ADMIN)
    assert out.id == 5 and len(out.onus) == 2
    assert len(db.statements) == 1
    sql = " ".join(_sql(db).lower().split())
    # Scope OLT daftar ONU wajib di ON LEFT JOIN, bukan WHERE:
    # di WHERE splitter tanpa ONU dalam scope ikut hilang (404
    # palsu), padahal baris splitter-nya sah terlihat pemanggil.
    assert "onus.olt_id in" in sql
    assert sql.index("onus.olt_id in") < sql.rindex(" where ")


@pytest.mark.asyncio
async def test_detail_splitter_hantu_404_satu_statement():
    db = _Db([])
    with pytest.raises(NotFoundError):
        await master_data_service.get_splitter(db, 99, _SUPER)
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_detail_splitter_id_rusak_422_tanpa_query():
    db = _Db(_ROWS)
    with pytest.raises(ValidationAppError):
        await master_data_service.get_splitter(db, "x", _SUPER)
    assert db.statements == []
