"""Putaran 513 (rotasi backend E kinerja + F tes).

Seri Graph Data per ONU (halaman grafik per ONU terpaginasi 12,
jadi 12 panggilan seri per muat) dan pratinjau/hapus histori per
serial menyelesaikan serial menjadi id ONU lewat satu statement
_onu_ids (putaran 189), tetapi hasilnya dikembalikan sebagai
subquery select(Onu.id).where(id == id_yang_sudah_diketahui),
sehingga _materialize_onu_ids yang selalu dipanggil sesudahnya
menjalankan statement kedua hanya untuk membaca kembali id yang
baru saja ditemukan. Semua pemanggil aplikasi _onu_ids langsung
mematerialisasi hasilnya, jadi cabang serial kini mengembalikan
daftar id konkret dan _materialize_onu_ids meneruskan daftar apa
adanya tanpa menyentuh DB. Cabang OLT/scope tetap subquery dan
tetap dimaterialisasi seperti sebelumnya.
"""

import pytest

from app.core.exceptions import NotFoundError, ValidationAppError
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
    """Sesi palsu penghitung statement, menjawab baris preset."""

    def __init__(self, rows):
        self.rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return _Result(self.rows)


def _superadmin():
    return User(id=1, username="root", full_name="Root",
                role="superadmin", admin_id=None)


async def test_serial_series_scope_one_statement_total():
    db = _FakeDb([(5, 0, 1)])
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _superadmin(), None, "HWTC1"))
    assert ids == [5]
    assert len(db.statements) == 1


async def test_serial_delete_scope_deleted_row_one_statement_total():
    db = _FakeDb([(6, 1, 0)])
    ids = await gd._materialize_onu_ids(
        db, await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                              include_deleted=True))
    assert ids == [6]
    assert len(db.statements) == 1


async def test_materialize_concrete_list_never_touches_db():
    db = _FakeDb([(99, 0, 0)])
    assert await gd._materialize_onu_ids(db, [5, 6]) == [5, 6]
    assert await gd._materialize_onu_ids(db, []) == []
    assert db.statements == []


async def test_serial_miss_and_ambiguity_unchanged():
    db = _FakeDb([])
    with pytest.raises(NotFoundError):
        await gd._onu_ids(db, _superadmin(), None, "HWTC1")
    db = _FakeDb([(5, 0, 0), (6, 0, 0)])
    with pytest.raises(ValidationAppError):
        await gd._onu_ids(db, _superadmin(), None, "HWTC1",
                          include_deleted=True)
