"""Putaran 373 E/F: _preset_out tanpa model_validate+model_copy.

Daftar preset (plafon MASTER_LIST_MAX 5.000 baris) membangun
OnuPresetOut lewat model_validate(preset) from_attributes lalu
model_copy untuk membersihkan nama profil dan mengisi onu_count.
Konstruksi langsung dengan field yang sama menghasilkan model
yang identik (validasi skema yang sama, satu kali), tanpa
introspeksi atribut dan salinan model per baris.
"""
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.schemas.master_data import OnuPresetOut
from app.services import master_data_service


def _preset(**kw):
    base = dict(
        id=3, owner_id=7, name="rumah", onu_type_id=2, vlan=100,
        download_profile="SMARTOLT-100M-DN", upload_profile="50M-UP",
        onu_mode="routing", wan_mode="pppoe", zone_id=5,
        splitter_id=None)
    base.update(kw)
    return SimpleNamespace(**base)


def test_preset_out_tanpa_model_validate_per_baris(monkeypatch):
    calls = []
    orig = OnuPresetOut.model_validate.__func__

    def counting(cls, *a, **kw):
        calls.append(1)
        return orig(cls, *a, **kw)

    monkeypatch.setattr(OnuPresetOut, "model_validate",
                        classmethod(counting))
    rows = [master_data_service._preset_out(_preset(id=i), 2)
            for i in range(50)]
    assert calls == []
    assert rows[0].model_dump() == {
        "id": 0, "owner_id": 7, "name": "rumah", "onu_type_id": 2,
        "vlan": 100, "download_profile": "100M-DN",
        "upload_profile": "50M-UP", "onu_mode": "routing",
        "wan_mode": "pppoe", "zone_id": 5, "splitter_id": None,
        "onu_count": 2}


def test_preset_out_semantik_pembersihan_dan_korup():
    # Profil kosong/None menjadi None (putaran 532: teks opsional
    # kanonis domain tulisnya), onu_count bawaan 0.
    out = master_data_service._preset_out(
        _preset(download_profile=None, upload_profile=""))
    assert out.download_profile is None
    assert out.upload_profile is None
    assert out.onu_count == 0
    # Profil korup bukan-teks menjadi None yang sama (putaran
    # 532), bukan menggagalkan seluruh daftar preset.
    out = master_data_service._preset_out(_preset(download_profile=123))
    assert out.download_profile is None
    with pytest.raises(ValidationError):
        master_data_service._preset_out(_preset(id=True))
    # Atribut hilang menjadi galat validasi, bukan AttributeError.
    incomplete = _preset()
    del incomplete.name
    with pytest.raises(ValidationError):
        master_data_service._preset_out(incomplete)
