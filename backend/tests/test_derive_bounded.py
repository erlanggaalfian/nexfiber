"""Derive WAN Detail ONU berbatas tunggu (insiden 2026-12-05).

Fetch ACS yang lambat (pernah 21,9 seconds on ONU 652) is not boleh
menahan respons GET Detail ONU: derive_wan_modes_bounded menjawab
pending dalam batas tunggu, derive diteruskan di latar belakang,
dan hasil berikutnya terbaca dari cache.
"""
import asyncio
import time
from types import SimpleNamespace

import pytest

from app.services import tr069_service

DERIVED = {"onu_mode": "routing", "wan_mode": "pppoe",
           "pppoe_username": "user@isp", "pppoe_password": None,
           "wan_ip_address": "172.29.1.2", "wan_vlan": 15}


@pytest.fixture(autouse=True)
def _clean_cache():
    tr069_service._DERIVE_CACHE.clear()
    tr069_service._DERIVE_TASKS.clear()
    yield
    tr069_service._DERIVE_CACHE.clear()
    tr069_service._DERIVE_TASKS.clear()


def _onu():
    return SimpleNamespace(
        id=652, config_method="tr069", onu_mode=None, wan_mode=None,
        pppoe_username=None, pppoe_password_enc=None,
        wan_ip_address=None, wan_vlan=None)


@pytest.mark.asyncio
async def test_derive_cepat_mengembalikan_derived(monkeypatch):
    async def fake_derive(db, onu):
        return DERIVED

    monkeypatch.setattr(tr069_service, "derive_wan_modes", fake_derive)
    derived, pending = await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert pending is False
    assert derived["wan_mode"] == "pppoe"


@pytest.mark.asyncio
async def test_derive_lambat_menjawab_pending_dalam_batas(monkeypatch):
    gate = asyncio.Event()

    async def fake_derive(db, onu):
        await gate.wait()
        return DERIVED

    monkeypatch.setattr(tr069_service, "derive_wan_modes", fake_derive)
    monkeypatch.setattr(tr069_service, "_DERIVE_WAIT_S", 0.2)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, model, pk):
            return _onu()

        async def commit(self):
            pass

    monkeypatch.setattr(tr069_service, "_derive_session_factory",
                        lambda: (lambda: FakeSession()))
    start = time.monotonic()
    derived, pending = await tr069_service.derive_wan_modes_bounded(None, _onu())
    elapsed = time.monotonic() - start
    assert pending is True
    assert derived is None
    assert elapsed < 2.0
    # Latar belakang menyelesaikan derive dan mengisi cache.
    task = tr069_service._DERIVE_TASKS.get(652)
    assert task is not None
    gate.set()
    await asyncio.wait_for(task, timeout=5)
    derived2, pending2 = await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert pending2 is False
    assert derived2["wan_mode"] == "pppoe"


@pytest.mark.asyncio
async def test_cache_fresh_tidak_derive_ulang(monkeypatch):
    calls = 0

    async def fake_derive(db, onu):
        nonlocal calls
        calls += 1
        return DERIVED

    monkeypatch.setattr(tr069_service, "derive_wan_modes", fake_derive)
    await tr069_service.derive_wan_modes_bounded(None, _onu())
    await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert calls == 1


@pytest.mark.asyncio
async def test_refetch_saat_pending_tidak_menumpuk_derive(monkeypatch):
    """Refetch frontend selama pending memakai derive yang berjalan.

    Bentuk lama menumpuk derive baru tiap refetch 3 second limit: beberapa
    derive berebut NBI dan sesi for ONU yang sama, dan derive
    pertama yang selesai bisa tertimpa cache dari derive berikutnya.
    """
    gate = asyncio.Event()
    calls = 0

    async def fake_derive(db, onu):
        nonlocal calls
        calls += 1
        await gate.wait()
        return DERIVED

    monkeypatch.setattr(tr069_service, "derive_wan_modes", fake_derive)
    monkeypatch.setattr(tr069_service, "_DERIVE_WAIT_S", 0.2)

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def get(self, model, pk):
            return _onu()

        async def commit(self):
            pass

    monkeypatch.setattr(tr069_service, "_derive_session_factory",
                        lambda: (lambda: FakeSession()))
    _d, pending = await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert pending is True
    _d, pending = await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert pending is True
    assert calls == 1
    gate.set()
    task = tr069_service._DERIVE_TASKS.get(652)
    await asyncio.wait_for(task, timeout=5)
    derived, pending = await tr069_service.derive_wan_modes_bounded(None, _onu())
    assert pending is False
    assert derived["wan_mode"] == "pppoe"
    assert calls == 1


def test_apply_derived_wan_membersihkan_pppoe_saat_bukan_pppoe():
    onu = _onu()
    onu.pppoe_username = "lama@isp"
    onu.pppoe_password_enc = "cipher"
    changed = tr069_service.apply_derived_wan(onu, {
        "onu_mode": "routing", "wan_mode": "dhcp",
        "pppoe_username": None, "pppoe_password": None,
        "wan_ip_address": "172.29.1.9", "wan_vlan": 15})
    assert changed is True
    assert onu.pppoe_username is None
    assert onu.pppoe_password_enc is None
    assert onu.wan_ip_address == "172.29.1.9"
