"""Putaran 16: nama tipe ONU fragmen berakhir tanda hubung tidak diadopsi.

Bukti live 2026-12-04: ONU FHTTC239B49B (WNG 1/2/7:8) tersimpan bertipe
"FIBERHOME-" dan katalog master "FIBERHOME-" tercipta otomatis. Nama
berakhir "-" adalah potongan wrap kolom Type baseinfo (atau string SNMP
terpotong), bukan nama tipe utuh: parser, sinkron metadata SNMP, sinkron
inventaris, pembuatan katalog otomatis, dan API manual kini menolaknya
sebagai tidak terbaca, serial tetap ter-resolve dan string utuh lama
tidak ditimpa potongan.
"""

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.drivers.zte_c320 import _parse_onu_baseinfo
from app.schemas.master_data import OnuTypeCreate, OnuTypeUpdate
from app.services import master_data_service, sync_service


# --- parser baseinfo ---------------------------------------------------------

def test_baseinfo_fragment_type_ending_dash_is_unread_serial_kept():
    text = (
        "gpon-onu_1/2/7:8    FIBERHOME-  sn      SN:FHTTC239B49B         ready\n"
        "gpon-onu_1/2/7:9    ALL-ONT     sn      SN:ZTEGC70B7894         ready\n"
        "OLT_32O_WNG#\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 7, 8)] == ("FHTTC239B49B", None)
    assert rows[(2, 7, 9)] == ("ZTEGC70B7894", "ALL-ONT")


def test_baseinfo_merged_type_still_ending_dash_is_unread():
    text = (
        "gpon-onu_1/2/7:8    FIBERHOME-  sn      SN:FHTTC239B49B         ready\n"
        "                    AN5506-                                     \n"
        "OLT_32O_WNG#\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 7, 8)] == ("FHTTC239B49B", None)


def test_baseinfo_merged_full_type_still_adopted():
    text = (
        "gpon-onu_1/2/7:8    FIBERHOME-  sn      SN:FHTTC239B49B         ready\n"
        "                    AN5506-04                                   \n"
        "OLT_32O_WNG#\n"
    )
    rows = _parse_onu_baseinfo(text)
    assert rows[(2, 7, 8)] == ("FHTTC239B49B", "FIBERHOME-AN5506-04")


# --- katalog otomatis dan API manual -----------------------------------------

async def test_get_or_create_onu_type_refuses_fragment():
    assert await master_data_service.get_or_create_onu_type(None, "FIBERHOME-") is None
    assert await master_data_service.get_or_create_onu_type(None, "  ") is None


def test_onu_type_api_rejects_fragment_name():
    with pytest.raises(ValidationError):
        OnuTypeCreate(name="FIBERHOME-")
    with pytest.raises(ValidationError):
        OnuTypeUpdate(name="FIBERHOME-")
    assert OnuTypeCreate(name="FIBERHOME-AN5506-04").name == "FIBERHOME-AN5506-04"
    assert OnuTypeUpdate(name="ZTE-F609").name == "ZTE-F609"


# --- sinkron metadata SNMP: fragmen tidak menimpa string utuh -----------------

class _MetaDriver:
    def __init__(self, samples):
        self._samples = samples

    async def fetch_onu_metadata(self):
        return self._samples


def _existing_onu():
    return SimpleNamespace(
        id=7, serial_number="FHTTC239B49B", name="Sdr Reza",
        customer_name="Sdr Reza", device_name="Sdr Reza",
        description=None, device_description=None,
        onu_type="FIBERHOME-AN5506-04", onu_type_id=255,
    )


async def test_metadata_snmp_fragment_type_does_not_overwrite_full_type(monkeypatch):
    from app.drivers.types import OnuMetadataSample
    from app.services import onboarding_sync

    existing = _existing_onu()

    async def fake_by_position(_db, _olt_id):
        return {(2, 7, 8): existing}

    async def fake_derived(_db, _olt, _driver, **_kw):
        return {}

    type_calls = []

    async def fake_type(_db, name):
        type_calls.append(name)
        return SimpleNamespace(id=99)

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync, "sync_onu_metadata", fake_derived)
    monkeypatch.setattr(sync_service.master_data_service,
                        "get_or_create_onu_type", fake_type)

    sample = OnuMetadataSample(
        slot=2, port=7, onu_id=8, name="Sdr Reza", description=None,
        onu_type="FIBERHOME-", serial_number="FHTTC239B49B")
    out = await sync_service.sync_onu_metadata_snmp(
        SimpleNamespace(), SimpleNamespace(id=31), _MetaDriver([sample]))
    assert existing.onu_type == "FIBERHOME-AN5506-04"
    assert existing.onu_type_id == 255
    assert type_calls == []
    assert out["types_adopted"] == 0


async def test_metadata_snmp_full_type_still_adopted(monkeypatch):
    from app.drivers.types import OnuMetadataSample
    from app.services import onboarding_sync

    existing = _existing_onu()
    existing.onu_type = "FIBERHOME-"
    existing.onu_type_id = None

    async def fake_by_position(_db, _olt_id):
        return {(2, 7, 8): existing}

    async def fake_derived(_db, _olt, _driver, **_kw):
        return {}

    async def fake_type(_db, _name):
        return SimpleNamespace(id=99)

    monkeypatch.setattr(sync_service, "_onus_by_position", fake_by_position)
    monkeypatch.setattr(onboarding_sync, "sync_onu_metadata", fake_derived)
    monkeypatch.setattr(sync_service.master_data_service,
                        "get_or_create_onu_type", fake_type)

    sample = OnuMetadataSample(
        slot=2, port=7, onu_id=8, name="Sdr Reza", description=None,
        onu_type="FIBERHOME-AN5506-04", serial_number="FHTTC239B49B")
    out = await sync_service.sync_onu_metadata_snmp(
        SimpleNamespace(), SimpleNamespace(id=31), _MetaDriver([sample]))
    assert existing.onu_type == "FIBERHOME-AN5506-04"
    assert existing.onu_type_id == 99
    assert out["types_adopted"] == 1
