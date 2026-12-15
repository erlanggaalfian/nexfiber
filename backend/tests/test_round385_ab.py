"""Putaran 385 A/B: hitungan ONU per preset ter-scope pemanggil.

Preset memang owner-scoped, tetapi onu_count daftar preset
menghitung ONU aktif mana pun yang merujuk preset itu, termasuk
ONU pada OLT di luar scope pemanggil (akses bersama dicabut,
OLT berpindah pemilik, atau tautan warisan lintas tenant).
Angka itu membocorkan volume pemakaian tenant lain dan tidak
menjumlah ke ONU yang bisa dilihat pemanggil, pola yang sama
dengan hitungan tipe ONU dan profil kecepatan yang sudah
ter-scope (putaran 211). Superadmin tetap melihat total global,
dan guard hapus preset tetap menghitung global di service.
"""

from types import SimpleNamespace

import pytest

from app.services import master_data_service


def _sql(stmt) -> str:
    return str(stmt.compile(compile_kwargs={"literal_binds": True}))


class _Db:
    def __init__(self):
        self.statements = []

    async def execute(self, stmt, *_a, **_kw):
        self.statements.append(_sql(stmt))
        return iter([])


@pytest.mark.asyncio
async def test_preset_onu_count_scoped_for_admin():
    db = _Db()
    admin = SimpleNamespace(id=5, role="admin", admin_id=None)
    rows, total = await master_data_service.list_presets_page(db, admin)
    assert rows == [] and total == 0
    assert "onus.olt_id IN" in db.statements[0]


@pytest.mark.asyncio
async def test_preset_onu_count_global_for_superadmin():
    db = _Db()
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    rows, total = await master_data_service.list_presets_page(db, superadmin)
    assert rows == [] and total == 0
    assert "onus.olt_id IN" not in db.statements[0]
