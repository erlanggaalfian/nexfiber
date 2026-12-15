"""Putaran 408 A/B: hitungan ONU per zone ter-scope pemanggil.

Zone memang owner-scoped, tetapi onu_count daftar/detail zone
menghitung ONU aktif mana pun yang merujuk zone itu, termasuk
ONU pada OLT di luar scope pemanggil (akses bersama dicabut,
OLT berpindah pemilik, atau tautan warisan lintas tenant).
Angka itu membocorkan volume pemakaian tenant lain dan tidak
menjumlah ke ONU yang bisa dilihat pemanggil, saudara persis
hitungan preset yang di-scope putaran 385 dan tipe ONU
putaran 211. Superadmin tetap melihat total global, dan guard
hapus zone tetap menghitung global di service. splitter_count
tidak berubah: splitter yang merujuk zone terlihat pemilik
zone lewat zone itu sendiri.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import NotFoundError
from app.services import master_data_service


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


class _Result(list):
    def first(self):
        return self[0] if self else None


class _Db:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(_sql(stmt))
        return _Result()


@pytest.mark.asyncio
async def test_zone_onu_count_scoped_for_admin_list():
    db = _Db()
    admin = SimpleNamespace(id=5, role="admin", admin_id=None)
    rows, total = await master_data_service.list_zones_page(db, admin, None)
    assert rows == [] and total == 0
    assert "onus.olt_id IN" in db.statements[0]


@pytest.mark.asyncio
async def test_zone_onu_count_scoped_for_admin_detail():
    db = _Db()
    admin = SimpleNamespace(id=5, role="admin", admin_id=None)
    with pytest.raises(NotFoundError):
        await master_data_service.get_zone(db, 7, admin)
    assert "onus.olt_id IN" in db.statements[0]


@pytest.mark.asyncio
async def test_zone_onu_count_global_for_superadmin():
    db = _Db()
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    rows, total = await master_data_service.list_zones_page(
        db, superadmin, None)
    assert rows == [] and total == 0
    assert "onus.olt_id IN" not in db.statements[0]
