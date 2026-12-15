"""Putaran 192 (rotasi backend E kinerja + F tes).

- E192-1: cache Graph Data berkunci cakupan (titik seri, cakupan
  rollup, armada, hitungan stats, ujung tertua stats) only menyapu
  entri KEDALUWARSA saat melewati 256 entri. Kunci per serial ONU
  lahir tiap halaman Graph Data (12 serial x 2 jenis x rentang),
  dan entri segar is not pernah terbuang: sesi paging cepat
  menumpuk ratusan entri segar (titik seri 1m = 360 titik per
  entri) tanpa plafon selama proses hidup. Kini simpan berbatas
  keras: entri kedaluwarsa dibuang lebih dulu, lalu entri tertua
  sampai plafon 256, pola plafon cache faults putaran 190 dan
  cache koalesensi traffic. Cache miss after eviksi menghitung
  ulang seperti biasa; is not ada semantik data yang berubah.
- E192-2: cache daftar device GenieACS dan kuncinya is not punya
  sapuan sama sekali, berbeda dengan cache faults saudaranya
  (putaran 190) yang berplafon 32 + pemangkasan kunci. Kunci
  device contains id transport: transport baru (klien tes, atau
  perubahan konfigurasi NBI) melahirkan entri + kunci baru yang
  is not pernah dibuang. Kini _store_devices_cache menerapkan
  plafon dan pemangkasan kunci yang sama dengan faults.

Tes membuktikan pertumbuhan tak terbatas on kode lama (300
kunci segar bertahan semua) dan plafon on kode baru, plus
penjaga regresi: generasi basi tetap ditolak, entri kedaluwarsa
terbuang sebelum entri segar tertua, dan hit cache armada tetap
melayani tanpa query ulang.
"""

import asyncio
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import httpx
import pytest

from app.services import genieacs_service as acs
from app.services import graph_data_service as gd


@pytest.fixture(autouse=True)
def _clean_caches():
    gd._series_cache.clear()
    gd._coverage_cache.clear()
    gd._fleet_cache.clear()
    gd._stats_count_cache.clear()
    gd._stats_oldest_cache.clear()
    acs._devices_cache.clear()
    acs._devices_locks.clear()
    yield
    gd._series_cache.clear()
    gd._coverage_cache.clear()
    gd._fleet_cache.clear()
    gd._stats_count_cache.clear()
    gd._stats_oldest_cache.clear()
    acs._devices_cache.clear()
    acs._devices_locks.clear()


# ---------------------------------------------------------------- E192-1


def test_series_cache_hard_cap():
    gen = gd._cache_generation
    for i in range(300):
        gd._store_series_points(("traffic", "1m", (i,), None), [i], gen)
    assert len(gd._series_cache) <= 256
    # Entri terbaru bertahan, entri segar tertua terbuang lebih dulu.
    assert ("traffic", "1m", (299,), None) in gd._series_cache
    assert ("traffic", "1m", (0,), None) not in gd._series_cache


def test_series_cache_expired_evicted_before_fresh():
    gen = gd._cache_generation
    now = time.monotonic()
    # Satu entri kedaluwarsa + 255 segar = tepat di plafon.
    gd._series_cache[("traffic", "1d", (9999,), None)] = (
        now - gd._SERIES_CACHE_TTL_S - 1, gen, [])
    for i in range(255):
        gd._store_series_points(("traffic", "1d", (i,), None), [i], gen)
    gd._store_series_points(("traffic", "1d", (255,), None), [255], gen)
    assert len(gd._series_cache) <= 256
    assert ("traffic", "1d", (9999,), None) not in gd._series_cache
    # Entri segar tertua tidak ikut terbuang: yang kedaluwarsa yang pergi.
    assert ("traffic", "1d", (0,), None) in gd._series_cache


def test_series_cache_stale_generation_still_rejected():
    gd._store_series_points(("traffic", "1d", (1,), None), [1],
                            gd._cache_generation + 1)
    assert gd._series_cache == {}


def test_stats_count_cache_hard_cap():
    for i in range(300):
        gd._store_stats_count(("traffic", (i,)), i, gd._cache_generation)
    assert len(gd._stats_count_cache) <= 256
    assert ("traffic", (299,)) in gd._stats_count_cache
    assert ("traffic", (0,)) not in gd._stats_count_cache


def test_stats_oldest_cache_hard_cap():
    gen = gd._cache_generation
    for i in range(300):
        gd._store_stats_oldest(("signal", (i,)), None, gen)
    assert len(gd._stats_oldest_cache) <= 256
    assert ("signal", (299,)) in gd._stats_oldest_cache
    assert ("signal", (0,)) not in gd._stats_oldest_cache


class _FakePgDb:
    """Sesi fake berdialek postgresql: cache Graph Data aktif."""

    def __init__(self):
        self.bind = SimpleNamespace(
            dialect=SimpleNamespace(name="postgresql"))
        self.executes = 0

    async def execute(self, stmt):
        self.executes += 1
        now = datetime(2026, 12, 8, tzinfo=UTC)
        return [(now, None)]


def test_fleet_cache_hard_cap_and_hit():
    db = _FakePgDb()

    async def run():
        for i in range(300):
            await gd._fleet_arrays(db, [i])
        assert len(gd._fleet_cache) <= 256
        assert (299,) in gd._fleet_cache
        assert (0,) not in gd._fleet_cache
        # Hit sesudah eviksi tetap melayani tanpa query ulang.
        before = db.executes
        arrays = await gd._fleet_arrays(db, [299])
        assert db.executes == before
        assert arrays[3] == 1

    asyncio.run(run())


def test_coverage_cache_hard_cap():
    gen = gd._cache_generation
    for i in range(300):
        gd._store_coverage(("traffic", (i,), None, None, None), [i], gen)
    assert len(gd._coverage_cache) <= 256
    assert ("traffic", (299,), None, None, None) in gd._coverage_cache
    assert ("traffic", (0,), None, None, None) not in gd._coverage_cache


# ---------------------------------------------------------------- E192-2


def _devices_client() -> acs.GenieAcsClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


def test_devices_cache_hard_cap_and_lock_prune():
    async def run():
        clients = [_devices_client() for _ in range(40)]
        for client in clients:
            assert await client.list_devices() == []
        assert len(acs._devices_cache) <= acs._DEVICES_CACHE_MAX
        # Kunci entri yang terbuang ikut dipangkas (tidak sedang dipegang).
        assert len(acs._devices_locks) <= acs._DEVICES_CACHE_MAX
        # Klien terakhir tetap ter-cache: panggilan ulang tanpa download baru
        # dibuktikan dari entri yang sama persis (identitas daftar).
        key = (clients[-1]._base, id(clients[-1]._transport))
        assert key in acs._devices_cache
        assert await clients[-1].list_devices() is acs._devices_cache[key][1]

    asyncio.run(run())


def test_devices_cache_expired_swept_first():
    now = time.monotonic()
    stale_key = ("http://lama", None)
    acs._devices_cache[stale_key] = (now - acs.DEVICES_CACHE_TTL_S - 1, [])
    acs._devices_locks[stale_key] = asyncio.Lock()
    for i in range(acs._DEVICES_CACHE_MAX):
        acs._store_devices_cache((f"http://h{i}", None), [])
    assert stale_key not in acs._devices_cache
    assert stale_key not in acs._devices_locks
    assert len(acs._devices_cache) <= acs._DEVICES_CACHE_MAX
