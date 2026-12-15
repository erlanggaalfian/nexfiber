"""Putaran 447 (rotasi E kinerja + F tes).

E447-1: penghangat seri Graph Data tidak membuka sesi DB saat
tidak ada pekerjaan. Gerbang permintaan putaran 324 menutup
agregasi latar saat tidak ada permintaan seri armada dalam
jendela, dan penyegar stats sudah membuktikan pola itu dengan
tidak membuka sesi sama sekali saat idle (tes E324-4). Tetapi
_warm_series_once tetap membuka sesi (checkout pool) tiap
_SERIES_WARM_INTERVAL_S (30 detik) selamanya, termasuk saat
idle total dan saat semua entri yang diminta masih segar:
2.880 checkout sesi per hari tanpa satu pun query. Rencana
kerja (kombinasi diminta + kunci basi) kini dinilai sebelum
sesi dibuka; sesi hanya dibuka bila ada kombinasi basi yang
benar-benar akan dihitung.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.services import graph_data_service as graph_svc


class _WarmDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


@pytest.mark.asyncio
async def test_e447_1_warmer_idle_tidak_membuka_sesi(monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _WarmDb()

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls.append(kind)
        return ["titik"]

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    graph_svc._series_cache.clear()
    # Tanpa permintaan seri armada: gerbang 324 menutup agregasi,
    # dan sesi DB pun tidak boleh dibuka (pola penyegar stats).
    await graph_svc._warm_series_once(session_factory=factory)
    assert calls == []
    assert sessions == []


@pytest.mark.asyncio
async def test_e447_1_warmer_semua_segar_tidak_membuka_sesi(monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _WarmDb()

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls.append(kind)
        return ["titik"]

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    graph_svc._note_series_demand("signal", "1d")
    for edge in graph_svc._series_warm_edges(datetime.now(UTC)):
        graph_svc._store_series_points(
            ("signal", "1d", None, edge), ["lama"],
            graph_svc._cache_generation)
    # Diminta tetapi masih segar: tidak ada yang dihitung, jadi
    # tidak ada alasan membuka sesi pada tick ini.
    await graph_svc._warm_series_once(session_factory=factory)
    assert calls == []
    assert sessions == []


@pytest.mark.asyncio
async def test_e447_1_warmer_basi_tetap_menghangatkan(monkeypatch):
    sessions = []
    calls = []

    def factory():
        sessions.append(1)
        return _WarmDb()

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls.append((kind, onu_ids))
        return ["titik"]

    async def fake_epoch(db):
        return 0

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    monkeypatch.setattr(graph_svc, "_graph_epoch", fake_epoch)
    graph_svc._note_series_demand("signal", "1d")
    graph_svc._series_cache.clear()
    # Diminta dan basi: sesi dibuka dan kombinasi itu dihangatkan,
    # persis perilaku sebelum perbaikan.
    await graph_svc._warm_series_once(session_factory=factory)
    assert sessions == [1]
    assert calls == [("signal", None)]
    assert {k[:2] for k in graph_svc._series_cache} == {("signal", "1d")}
