"""Putaran 531 (rotasi backend E kinerja jalur panas + F tes).

Cabang OLT graph_data_service._onu_ids (seri Graph Data per OLT,
pratinjau/hapus histori per OLT, seri PON): gerbang OLT dalam
cakupan dibaca sebagai scalar terpisah, lalu hasilnya dikembalikan
sebagai subquery select(Onu.id) yang langsung dimaterialisasi
pemanggil, jadi dua statement berurutan per permintaan hanya untuk
menjawab daftar id ONU satu OLT. Putaran 513 sudah menutup bentuk
yang sama pada cabang serial; cabang OLT kini membaca gerbang dan
daftar idnya dalam satu statement outer join (baris OLT tanpa ONU
tetap menjawab daftar kosong, OLT hilang/di luar cakupan tetap
404, ONU terhapus tetap ikut seperti subquery lama).
"""

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.models.user import User
from app.services import graph_data_service as gd


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)

    def scalars(self):
        return self

    def all(self):
        return [row[0] for row in self._rows]


class _FakeDb:
    """Sesi palsu penghitung statement.

    Menjawab menurut bentuk statement supaya bentuk lama (scalar
    gerbang + materialisasi subquery) dan bentuk baru (satu outer
    join) sama-sama menghasilkan id yang sama: yang dibedakan
    tes ini hanya jumlah statement-nya.
    """

    def __init__(self, *, olt_exists=True, onu_ids=(11, 12)):
        self.olt_exists = olt_exists
        self.onu_ids = list(onu_ids)
        self.statements = []

    def _sql(self, stmt):
        self.statements.append(stmt)
        return str(stmt.compile(dialect=postgresql.dialect()))

    async def scalar(self, stmt):
        self._sql(stmt)
        return 7 if self.olt_exists else None

    async def execute(self, stmt):
        sql = self._sql(stmt)
        if "LEFT OUTER JOIN" in sql:
            if not self.olt_exists:
                return _Result([])
            if not self.onu_ids:
                return _Result([(None, 7)])
            return _Result([(onu_id, 7) for onu_id in self.onu_ids])
        return _Result([(onu_id,) for onu_id in self.onu_ids])


def _superadmin():
    return User(id=1, username="root", full_name="Root",
                role="superadmin", admin_id=None)


def _admin():
    return User(id=2, username="admin", full_name="Admin",
                role="admin", admin_id=None)


async def test_olt_scope_one_statement_total():
    db = _FakeDb()
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _superadmin(), 7))
    assert ids == [11, 12]
    assert len(db.statements) == 1


async def test_olt_without_onu_empty_not_404_one_statement():
    db = _FakeDb(onu_ids=())
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _superadmin(), 7))
    assert ids == []
    assert len(db.statements) == 1


async def test_missing_olt_still_404_one_statement():
    db = _FakeDb(olt_exists=False)
    with pytest.raises(NotFoundError):
        await gd._onu_ids(db, _superadmin(), 7)
    assert len(db.statements) == 1


async def test_admin_scope_and_deleted_gate_in_same_statement():
    db = _FakeDb()
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _admin(), 7))
    assert ids == [11, 12]
    assert len(db.statements) == 1
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    # Gerbang lama non-superadmin: OLT belum terhapus dan dalam
    # scope pemilik/akses bersama, dinilai statement yang sama.
    assert "olts.deleted_at IS NULL" in sql
    assert "olt_access" in sql
    # ONU terhapus tetap ikut daftar (histori-nya tetap bisa
    # dibersihkan/ditampilkan), persis subquery lama tanpa
    # saringan onus.deleted_at.
    assert "onus.deleted_at" not in sql


async def test_superadmin_deleted_olt_still_allowed():
    db = _FakeDb()
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _superadmin(), 7))
    assert ids == [11, 12]
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    # Superadmin boleh menyentuh histori OLT terhapus: tidak ada
    # saringan deleted_at sama sekali pada statement-nya.
    assert "deleted_at" not in sql
