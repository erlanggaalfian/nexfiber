"""Putaran 334 E/F: plafon keras cache derive TR-069 dan
koalesensi derive yang dimulai bersamaan."""
import asyncio
import time
from types import SimpleNamespace

import pytest

from app.services import tr069_service

DERIVED = {"onu_mode": "routing", "wan_mode": "pppoe",
           "pppoe_username": "user@isp", "pppoe_password": None,
           "wan_ip_address": "172.29.1.2", "wan_vlan": 15}


@pytest.fixture(autouse=True)
def _clean():
    tr069_service._DERIVE_CACHE.clear()
    tr069_service._DERIVE_TASKS.clear()
    inflight = getattr(tr069_service, "_DERIVE_INFLIGHT", None)
    if inflight is not None:
        inflight.clear()
    yield
    tr069_service._DERIVE_CACHE.clear()
    tr069_service._DERIVE_TASKS.clear()
    if inflight is not None:
        inflight.clear()


def _onu():
    return SimpleNamespace(
        id=652, config_method="tr069", onu_mode=None, wan_mode=None,
        pppoe_username=None, pppoe_password_enc=None,
        wan_ip_address=None, wan_vlan=None,
        genieacs_device_id="dev-652", serial_number="HWTC652",
        deleted_at=None)


class _FakeSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, model, pk):
        return _onu()

    async def scalar(self, stmt):
        return None

    async def commit(self):
        pass


def _patch(monkeypatch, fake_derive, wait_s=0.2):
    monkeypatch.setattr(tr069_service, "derive_wan_modes", fake_derive)
    monkeypatch.setattr(tr069_service, "_DERIVE_WAIT_S", wait_s)
    monkeypatch.setattr(tr069_service, "_derive_session_factory",
                        lambda: (lambda: _FakeSession()))


def test_e334_1_derive_cache_hard_cap_fresh_entries():
    """Entri segar semua: sapuan kedaluwarsa lama tidak membuang
    apa pun, jadi cache tumbuh melewati ambang tanpa batas
    selama ONU berbeda terus dibuka dalam jendela TTL."""
    now = time.monotonic()
    for i in range(300):
        tr069_service._DERIVE_CACHE[i] = (now + i * 0.001, "dev",
                                          {"wan_mode": "dhcp"})
    tr069_service._store_derive_cache(10000, "dev", {"wan_mode": "pppoe"})
    assert len(tr069_service._DERIVE_CACHE) <= 256
    assert 10000 in tr069_service._DERIVE_CACHE
    # Yang tertua yang terbuang, yang segar terakhir bertahan.
    assert 0 not in tr069_service._DERIVE_CACHE
    assert 299 in tr069_service._DERIVE_CACHE


@pytest.mark.asyncio
async def test_e334_2_concurrent_derive_coalesced(monkeypatch):
    """Dua buka Detail ONU bersamaan dalam jendela tunggu awal:
    derive kedua tidak boleh menembak NBI lagi. Bentuk lama
    baru mendaftarkan task sesudah batas tunggu lewat, jadi
    pemanggil bersamaan sama-sama memulai derive."""
    gate = asyncio.Event()
    calls = 0

    async def fake_derive(db, onu):
        nonlocal calls
        calls += 1
        await gate.wait()
        return dict(DERIVED)

    _patch(monkeypatch, fake_derive)
    results = await asyncio.gather(
        tr069_service.derive_wan_modes_bounded(None, _onu()),
        tr069_service.derive_wan_modes_bounded(None, _onu()))
    assert calls == 1
    assert [pending for _d, pending in results] == [True, True]
    gate.set()
    task = tr069_service._DERIVE_TASKS.get(652)
    assert task is not None
    await asyncio.wait_for(task, timeout=5)
    derived, pending = await tr069_service.derive_wan_modes_bounded(
        None, _onu())
    assert pending is False
    assert derived["wan_mode"] == "pppoe"
    assert calls == 1


@pytest.mark.asyncio
async def test_e334_2_concurrent_fast_derive_shared(monkeypatch):
    calls = 0

    async def fake_derive(db, onu):
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return dict(DERIVED)

    _patch(monkeypatch, fake_derive, wait_s=2.0)
    results = await asyncio.gather(
        tr069_service.derive_wan_modes_bounded(None, _onu()),
        tr069_service.derive_wan_modes_bounded(None, _onu()))
    assert calls == 1
    assert [pending for _d, pending in results] == [False, False]
    assert all(d["wan_mode"] == "pppoe" for d, _p in results)
