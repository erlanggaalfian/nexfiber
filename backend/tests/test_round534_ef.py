"""Putaran 534 (rotasi E kinerja jalur panas + F tes).

GET /api/users/{id}/olt-access (checklist User Management)
membayar dua statement berurutan: get_user penuh yang hasilnya
dibuang (entitas User + username induk + turunan GROUP BY
hitungan OLT seluruh armada + konstruksi UserOut) hanya sebagai
gerbang keberadaan/visibilitas, lalu access_olt_ids. Kini
gerbang visibilitas yang sama dan daftar id akses dibaca dalam
satu statement outer join: pengguna hilang/di luar visibilitas
tetap 404, pengguna tanpa akses tetap daftar kosong, dan id
OLT terhapus/di luar scope aktor tetap tidak tampil.
"""

from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.core.exceptions import NotFoundError
from app.services import user_service

_SUPER = SimpleNamespace(id=1, role="superadmin", admin_id=None)
_ADMIN = SimpleNamespace(id=2, role="admin", admin_id=None)


class _Db:
    def __init__(self, rows):
        self._rows = rows
        self.statements = []

    async def execute(self, stmt):
        self.statements.append(stmt)
        return list(self._rows)


def _sql(db):
    return str(db.statements[0].compile(
        dialect=postgresql.dialect(),
        compile_kwargs={"literal_binds": True}))


@pytest.mark.asyncio
async def test_olt_access_one_statement_carries_gate_and_ids():
    db = _Db([(7, 3), (7, 5)])
    out = await user_service.get_olt_access(db, 7, _SUPER)

    assert out == [3, 5]
    assert len(db.statements) == 1
    sql = _sql(db)
    # Gerbang pengguna dan daftar akses satu statement outer
    # join; tanpa turunan agregat hitungan OLT get_user lama.
    assert "LEFT OUTER JOIN olt_access" in sql
    assert "LEFT OUTER JOIN olts" in sql
    assert "GROUP BY" not in sql
    # Pengguna ter-soft-delete dan OLT ter-soft-delete sama-sama
    # tersaring seperti dua pembacaan lama.
    assert sql.count("deleted_at IS NULL") >= 2


@pytest.mark.asyncio
async def test_olt_access_empty_is_empty_list_one_statement():
    db = _Db([(7, None)])
    out = await user_service.get_olt_access(db, 7, _SUPER)

    assert out == []
    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_olt_access_missing_user_404_one_statement():
    db = _Db([])
    with pytest.raises(NotFoundError):
        await user_service.get_olt_access(db, 7, _SUPER)

    assert len(db.statements) == 1


@pytest.mark.asyncio
async def test_olt_access_admin_visibility_and_scope_in_statement():
    db = _Db([(7, 3)])
    out = await user_service.get_olt_access(db, 7, _ADMIN)

    assert out == [3]
    assert len(db.statements) == 1
    sql = _sql(db)
    # Visibilitas Admin (anaknya atau dirinya, include_self
    # get_user lama) dan scope OLT aktor ikut statement yang
    # sama, bukan dinilai dari baris UserOut yang dibuang.
    assert "admin_id" in sql
    assert "owner_id" in sql
