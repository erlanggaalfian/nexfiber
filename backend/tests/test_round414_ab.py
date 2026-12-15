"""Putaran 414 A/B: onu_count baca-balik PATCH preset ter-scope.

Putaran 385 men-scope onu_count daftar preset ke OLT pemanggil,
tetapi baca-balik update_preset tetap menghitung ONU aktif mana
pun yang merujuk preset itu lewat repo.count_onus global. Admin
pemilik preset yang menekan simpan (termasuk PATCH tanpa
perubahan) menerima hitungan global, membocorkan volume ONU
tenant lain yang merujuk presetnya (tautan warisan lintas
tenant, OLT berpindah pemilik, akses bersama dicabut) dan
angkanya tidak sama dengan yang ditampilkan daftar. Superadmin
tetap total global; guard hapus preset tetap global.
"""

from types import SimpleNamespace

import pytest

from app.schemas.master_data import OnuPresetPatch
from app.services import master_data_service


def _preset():
    return SimpleNamespace(
        id=6, owner_id=2, name="Preset", onu_type_id=1, vlan=None,
        download_profile=None, upload_profile=None, onu_mode="routing",
        wan_mode="dhcp", zone_id=None, splitter_id=None)


class _Db:
    """Fake sesi: bacaan preset, cek nama, lalu hitungan ONU.

    Statement hitungan ditangkap sebagai SQL terkompilasi supaya
    predikat scope-nya bisa dinilai tanpa basis data.
    """

    def __init__(self, preset):
        self.preset = preset
        self.count_sql = None

    async def scalar(self, stmt):
        sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        if "count(" in sql:
            self.count_sql = sql
            return 3
        if stmt.column_descriptions[0].get("name") == "OnuPreset":
            return self.preset
        return None

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass


async def _patch_no_change(monkeypatch, user):
    preset = _preset()
    db = _Db(preset)

    async def _refs(_db, _merged, _user):
        pass

    monkeypatch.setattr(master_data_service, "_validate_preset_refs", _refs)
    monkeypatch.setattr(
        master_data_service, "effective_changes", lambda _o, _c: {})
    out = await master_data_service.update_preset(
        db, 6, OnuPresetPatch(), user)
    return db, out


@pytest.mark.asyncio
async def test_patch_preset_onu_count_scoped_for_admin(monkeypatch):
    admin = SimpleNamespace(id=2, role="admin", admin_id=None)
    db, out = await _patch_no_change(monkeypatch, admin)
    assert out.onu_count == 3
    assert db.count_sql is not None
    assert "onus.olt_id IN" in db.count_sql


@pytest.mark.asyncio
async def test_patch_preset_onu_count_global_for_superadmin(monkeypatch):
    superadmin = SimpleNamespace(id=1, role="superadmin", admin_id=None)
    db, out = await _patch_no_change(monkeypatch, superadmin)
    assert out.onu_count == 3
    assert db.count_sql is not None
    assert "onus.olt_id IN" not in db.count_sql
