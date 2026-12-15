"""Putaran 359 A/B: description opsional VLAN dan speed profile
wajib kanonis (strip tepi, kosong menjadi None) seperti
clean_optional_text di master lain.

Description VLAN masuk perintah config push_create sebagai
`description <teks>` dengan cadangan nama VLAN bila kosong
(vlan.description or vlan.name): description berisi spasi saja
truthy, jadi cadangan nama tidak pernah dipakai dan perintah
yang terkirim adalah `description    ` tanpa isi, bukan
deskripsi yang dimaksud operator. Spasi tepi juga tersimpan
apa adanya padahal perangkat membacanya tanpa spasi tepi.
Description speed profile kelas yang sama: "" dan "   " menjadi
dua keadaan berbeda dari tidak-ada.
"""

from types import SimpleNamespace

import pytest

from app.schemas.speed_profile import SpeedProfileCreate, SpeedProfileUpdate
from app.schemas.vlan import VlanCreate, VlanUpdate
from app.services import speed_profile_service, vlan_service


def test_vlan_description_blank_becomes_none_schema():
    body = VlanCreate(vlan_id=100, name="Internet", description="   ")
    assert body.description is None
    patch = VlanUpdate(description="  ")
    assert patch.description is None


def test_vlan_description_edges_stripped_schema():
    body = VlanCreate(vlan_id=100, name="Internet",
                      description="  Pelanggan rumahan  ")
    assert body.description == "Pelanggan rumahan"


def test_vlan_description_canonical_service_gate():
    values = vlan_service._validate_vlan_values(
        {"vlan_id": 100, "name": "Internet", "description": "   "},
        create=True)
    assert values["description"] is None
    values = vlan_service._validate_vlan_values(
        {"description": "  Pelanggan rumahan "}, create=False)
    assert values["description"] == "Pelanggan rumahan"


def test_speed_profile_description_blank_becomes_none():
    body = SpeedProfileCreate(name="10M", direction="download",
                              speed_kbps=10240, description="   ")
    assert body.description is None
    patch = SpeedProfileUpdate(description="  Paket rumahan ")
    assert patch.description == "Paket rumahan"
    values = {"description": "   "}
    speed_profile_service._validate_profile_values(values)
    assert values["description"] is None


@pytest.mark.asyncio
async def test_push_create_legacy_blank_description_falls_back_to_name(
        monkeypatch):
    """Baris warisan berdescription spasi saja: push memakai nama
    VLAN sebagai deskripsi, bukan perintah description kosong."""
    vlan = SimpleNamespace(id=7, olt_id=3, vlan_id=100, name="Internet",
                           description="   ", is_active=False)
    sent = {}

    class FakeDriver:
        async def create_vlan(self, vlan_id, description):
            sent["vlan_id"] = vlan_id
            sent["description"] = description
            return SimpleNamespace(ok=True)

    async def fake_load(db, job):
        return vlan

    async def fake_record(db, job, row, action, result):
        return None

    monkeypatch.setattr(vlan_service, "_load", fake_load)
    monkeypatch.setattr(vlan_service, "_record", fake_record)
    monkeypatch.setattr(vlan_service, "ensure_writes_allowed", lambda: None)
    monkeypatch.setattr(vlan_service, "debug_log", lambda result: "")
    result = await vlan_service.push_create(
        None, SimpleNamespace(id=9), FakeDriver())
    assert sent == {"vlan_id": 100, "description": "Internet"}
    assert vlan.is_active is True
    assert result == {"debug_log": ""}
