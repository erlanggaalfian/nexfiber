"""Putaran 376 E/F: daftar splitter dan tipe ONU tanpa iterasi
model_fields per baris.

_splitter_out (plafon MASTER_LIST_MAX 5.000, splitter tumbuh
±1 per 8-16 pelanggan) dan _onu_type_out menyusun dict lewat
dict-comp atas model_fields + getattr + set pengecualian yang
dibuat ulang tiap baris, lalu **fields ke konstruktor.
Konstruksi langsung field demi field (pola _zone_out)
menjalankan validasi skema yang sama satu kali dan
menghasilkan model identik tanpa dict perantara.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.services import master_data_service as svc


def _splitter(**over):
    base = dict(
        id=7, name="ODP-1", code="C1", type="odp", ratio="1:8",
        capacity=8, zone_id=3, parent_id=2, olt_id=1, pon_port_id=4,
        location="Jl. X", latitude=-6.2, longitude=106.8,
        insertion_loss_db=10.5, notes=None,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _onu_type(**over):
    base = dict(
        id=5, pon_type="gpon", name="HG8145V5", eth_ports=4,
        wifi_ssids=2, voip_ports=1, catv=False, capability="wifi",
        allow_custom_profiles=True, is_active=True,
    )
    base.update(over)
    return SimpleNamespace(**base)


def _counting(real):
    class Meta(type):
        @property
        def model_fields(cls):
            cls.accesses += 1
            return real.model_fields

    class Counting(metaclass=Meta):
        accesses = 0

        def __new__(cls, *args, **kwargs):
            return real(*args, **kwargs)

    return Counting


def test_list_outs_do_not_iterate_model_fields_per_row(monkeypatch):
    splitter_cls = _counting(svc.SplitterOut)
    onu_type_cls = _counting(svc.OnuTypeOut)
    monkeypatch.setattr(svc, "SplitterOut", splitter_cls)
    monkeypatch.setattr(svc, "OnuTypeOut", onu_type_cls)
    for i in range(50):
        svc._splitter_out(_splitter(id=i), "Zone A", "ODC-1", 3)
        svc._onu_type_out(_onu_type(id=i), 3, 1)
    assert splitter_cls.accesses == 0
    assert onu_type_cls.accesses == 0


def test_splitter_and_onu_type_out_semantics_unchanged():
    out = svc._splitter_out(_splitter(), "Zone A", "ODC-1", 3)
    assert out.model_dump() == {
        "id": 7, "name": "ODP-1", "code": "C1", "type": "odp",
        "ratio": "1:8", "capacity": 8, "zone_id": 3,
        "zone_name": "Zone A", "parent_id": 2, "parent_name": "ODC-1",
        "olt_id": 1, "pon_port_id": 4, "location": "Jl. X",
        "latitude": -6.2, "longitude": 106.8,
        "insertion_loss_db": 10.5, "notes": None, "onu_count": 3,
    }
    # FiniteFloat: non-finite menjadi None, bukan angka karangan.
    assert svc._splitter_out(
        _splitter(latitude=float("inf")), None, None, 0).latitude is None
    # Nilai korup tetap ditolak validasi skema yang sama.
    with pytest.raises(ValidationError):
        svc._splitter_out(_splitter(capacity="banyak"), None, None, 0)
    missing = _splitter()
    del missing.name
    with pytest.raises(AttributeError):
        svc._splitter_out(missing, None, None, 0)

    tout = svc._onu_type_out(_onu_type(), 3, 1)
    assert tout.model_dump() == {
        "id": 5, "pon_type": "gpon", "name": "HG8145V5",
        "eth_ports": 4, "wifi_ssids": 2, "voip_ports": 1,
        "catv": False, "capability": "wifi",
        "allow_custom_profiles": True, "is_active": True,
        "onu_count": 3, "preset_count": 1,
    }
    assert svc._onu_type_out(_onu_type(), 0).preset_count == 0
    with pytest.raises(ValidationError):
        svc._onu_type_out(_onu_type(eth_ports="empat"), 0)
