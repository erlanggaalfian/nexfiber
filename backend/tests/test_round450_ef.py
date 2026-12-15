"""Putaran 450 (rotasi E kinerja + F tes).

E450-1: penyegar latar stats Graph Data memindai kedua tabel
histori penuh tiap tick 120 detik selama ada permintaan stats
dalam jendela 600 detik, walau semua entri cache hitungan dan
ujung tertua yang akan disegarkannya baru saja disimpan jalur
sinkron stats() dan masih jauh dari kedaluwarsa TTL 300 detik.
Pemindaian itu terukur produksi ratusan ms per jenis atas
jutaan baris; mengulanginya saat cache masih segar hanya
membakar CPU dan mengusir halaman panas. Penyegar kini menilai
umur entri sebelum membuka sesi (pola penghangat seri putaran
447): tick dilewati tanpa sesi bila setiap cakupan yang akan
disegarkan (superadmin None plus cakupan ter-cache) punya
hitungan kedua jenis, dan ujung tertua untuk cakupan ter-scope,
yang umurnya belum mencapai ambang segar ulang
TTL - interval tick, sehingga entri tidak pernah kedaluwarsa
sebelum tick berikutnya sempat menyegarkannya. Entri hilang
atau melewati ambang tetap memicu pemindaian seperti semula.
"""

import time
from types import SimpleNamespace

import pytest

from app.services import graph_data_service as graph_svc


class _RefreshDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt, *a, **k):
        # Bacaan epoch _graph_epoch: satu baris skalar.
        return SimpleNamespace(scalar=lambda: 0)


def _seed_all(age_s: float) -> None:
    """Entri lengkap semua cakupan penyegar berumur age_s detik."""
    ts = time.monotonic() - age_s
    for kind in graph_svc.MODELS:
        graph_svc._stats_count_cache[(kind, None)] = (ts, 10)
        graph_svc._stats_count_cache[(kind, (101,))] = (ts, 4)
        graph_svc._stats_oldest_cache[(kind, (101,))] = (
            ts, graph_svc._cache_generation, None)


@pytest.mark.asyncio
async def test_e450_1_penyegar_stats_segar_tidak_membuka_sesi(monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _RefreshDb()

    async def fake_by_olt(db):
        calls.append(1)
        return ({"traffic": {}, "signal": {}},
                {"traffic": {}, "signal": {}})

    monkeypatch.setattr(graph_svc, "_compute_stats_by_olt", fake_by_olt)
    graph_svc._note_stats_demand()
    _seed_all(age_s=5.0)
    # Semua entri baru berumur 5 detik dari TTL 300: tick ini
    # tidak boleh membuka sesi apalagi memindai histori.
    await graph_svc._refresh_stats_once(session_factory=factory)
    assert sessions == []
    assert calls == []


@pytest.mark.asyncio
async def test_e450_1_penyegar_stats_mendekati_kedaluwarsa_tetap_menyegarkan(
        monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _RefreshDb()

    async def fake_by_olt(db):
        calls.append(1)
        return ({"traffic": {101: 41}, "signal": {101: 7}},
                {"traffic": {101: None}, "signal": {101: None}})

    monkeypatch.setattr(graph_svc, "_compute_stats_by_olt", fake_by_olt)
    graph_svc._note_stats_demand()
    # Umur melewati ambang TTL - interval: entri akan
    # kedaluwarsa sebelum tick berikutnya, jadi penyegaran
    # tetap berjalan dan cap umurnya maju.
    _seed_all(age_s=graph_svc._STATS_COUNT_TTL_S
              - graph_svc._STATS_REFRESH_INTERVAL_S + 5.0)
    await graph_svc._refresh_stats_once(session_factory=factory)
    assert sessions == [1]
    assert calls == [1]
    assert graph_svc._stats_count_cache[("traffic", None)][1] == 41
    assert graph_svc._stats_count_cache[("traffic", (101,))][1] == 41


@pytest.mark.asyncio
async def test_e450_1_penyegar_stats_entri_hilang_tetap_menyegarkan(
        monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _RefreshDb()

    async def fake_by_olt(db):
        calls.append(1)
        return ({"traffic": {}, "signal": {}},
                {"traffic": {}, "signal": {}})

    monkeypatch.setattr(graph_svc, "_compute_stats_by_olt", fake_by_olt)
    graph_svc._note_stats_demand()
    _seed_all(age_s=5.0)
    # Satu ujung tertua cakupan ter-scope hilang: cakupan itu
    # belum hangat, pemindaian tetap wajib.
    del graph_svc._stats_oldest_cache[("signal", (101,))]
    await graph_svc._refresh_stats_once(session_factory=factory)
    assert sessions == [1]
    assert calls == [1]
