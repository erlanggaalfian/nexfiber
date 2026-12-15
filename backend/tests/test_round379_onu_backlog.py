"""Putaran 379: item 3 antrean test ONU.

Customer ID tidak bisa diubah lewat PUT /api/onus/{id}/location:
LocationBody router tidak punya customer_id sehingga klien yang
mengirimnya kena unknown-field (extra=forbid), padahal service
update_location dan OnuInfoBody sudah mendukungnya. Perbaikan:
customer_id opsional di LocationBody (klien lama tanpa field itu
tetap jalan) dan router meneruskan exclude_unset supaya field yang
tidak dikirim tidak menjadi null eksplisit yang ditolak.
Validasi nilai (null/kosong/kontrol/duplikat) tetap satu tempat di
OnuInfoBody + _update_info_onu (DRY), tanpa validator duplikat.
"""

from types import SimpleNamespace

import pytest
from fastapi import Response
from pydantic import ValidationError as PydanticValidationError

from app.core.exceptions import ConflictError, ValidationAppError
from app.routers import onu_actions
from app.routers.onu_actions import LocationBody
from app.services import onu_action_service, onu_service

_BASE = {
    "zone_id": None, "splitter_id": None, "splitter_port": None,
    "customer_name": "Budi", "address": None, "contact": None,
    "latitude": None, "longitude": None,
}
_USER = SimpleNamespace(id=1, role="superadmin", admin_id=None)


class _Db:
    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _obj):
        pass

    async def scalar(self, *_a, **_k):
        return None


def _onu():
    return SimpleNamespace(
        id=7, olt_id=3, pon_port_id=9, serial_number="HWTC00000001",
        customer_id="CUST-LAMA", customer_name="Budi", name=None,
        description=None, address=None, phone=None, contact=None,
        external_id=None, zone_id=None, splitter_id=None,
        splitter_port=None, latitude=None, longitude=None, onu_index=11)


def _setup(monkeypatch, onu, taken=()):
    async def fake_onu(*_a, **_k):
        return onu, None

    async def fake_update_by_id(db, _onu_id, info, user):
        return await onu_service._update_info_onu(db, onu, info, user)

    async def fake_exists(_db, customer_id):
        return customer_id in taken

    async def fake_log(*_a, **_k):
        pass

    async def fake_get(_db, _onu_id, _user):
        return {"customer_id": onu.customer_id}

    monkeypatch.setattr(onu_action_service, "_onu_and_pon", fake_onu)
    monkeypatch.setattr(onu_service, "update_info_by_id", fake_update_by_id)
    monkeypatch.setattr(onu_service.onu_repo, "exists_customer_id", fake_exists)
    monkeypatch.setattr(onu_service, "log_activity", fake_log)
    monkeypatch.setattr(onu_service, "get_onu_by_id", fake_get)


async def _put(payload):
    body = LocationBody.model_validate(payload)
    return await onu_actions.update_location(
        7, body, Response(), db=_Db(), user=_USER)


async def test_location_customer_id_baru_tersimpan(monkeypatch):
    onu = _onu()
    _setup(monkeypatch, onu)
    out = await _put({**_BASE, "customer_id": " CUST-BARU "})
    assert onu.customer_id == "CUST-BARU"
    assert out == {"customer_id": "CUST-BARU"}


async def test_location_tanpa_customer_id_klien_lama_tetap_jalan(monkeypatch):
    onu = _onu()
    _setup(monkeypatch, onu)
    out = await _put(dict(_BASE))
    assert onu.customer_id == "CUST-LAMA"
    assert out == {"customer_id": "CUST-LAMA"}


async def test_location_customer_id_sama_milik_sendiri_lolos(monkeypatch):
    onu = _onu()
    _setup(monkeypatch, onu, taken={"CUST-LAMA"})
    out = await _put({**_BASE, "customer_id": "CUST-LAMA"})
    assert out == {"customer_id": "CUST-LAMA"}


async def test_location_customer_id_duplikat_onu_lain_409(monkeypatch):
    onu = _onu()
    _setup(monkeypatch, onu, taken={"CUST-MILIK-LAIN"})
    with pytest.raises(ConflictError, match="already used by another ONU"):
        await _put({**_BASE, "customer_id": "CUST-MILIK-LAIN"})
    assert onu.customer_id == "CUST-LAMA"


@pytest.mark.parametrize("bad", [None, "", "   ", "a\nb", "a\x00b"])
async def test_location_customer_id_rusak_ditolak(monkeypatch, bad):
    onu = _onu()
    _setup(monkeypatch, onu)
    with pytest.raises(ValidationAppError):
        await _put({**_BASE, "customer_id": bad})
    assert onu.customer_id == "CUST-LAMA"


def test_location_customer_id_lebih_50_ditolak_422():
    with pytest.raises(PydanticValidationError):
        LocationBody.model_validate({**_BASE, "customer_id": "x" * 51})
