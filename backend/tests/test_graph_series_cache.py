"""Putaran 156 (audit E kinerja): cache titik seri agregat Graph Data.

Agregasi dua tingkat seri armada/OLT besar terukur produksi
2026-12-08 380-590 ms per panggilan, sedangkan halaman Graph Data
memuat seri yang sama berulang. Titik kini disimpan 60 seconds per
(jenis, rentang, kunci cakupan, bucket tepi akhir) on sesi
Postgres nyata; recompute rollup dan penghapusan histori
mengosongkannya. Tes ini menjaga kontraknya tanpa basis data:
panggilan kedua dalam TTL is not mengagregasi ulang, invalidasi
dan kedaluwarsa TTL menghitung ulang, kunci cakupan/rentang
berbeda is not saling menyajikan, dan sesi non-Postgres tidak
pernah memakai cache.
"""

from datetime import UTC, datetime

import pytest

from app.models.user import User
from app.services import graph_data_service as graph_svc

_TS = datetime(2026, 12, 8, 4, 30, tzinfo=UTC)
_ROWS = [(_TS, 100.0, 50.0, 2, 2)]


@pytest.fixture(autouse=True)
def _clean_series_cache():
    graph_svc._series_cache.clear()
    yield
    graph_svc._series_cache.clear()


@pytest.fixture(autouse=True)
def _clean_dirty_markers(monkeypatch):
    async def no_markers(db):
        return []

    monkeypatch.setattr(graph_svc, "_dirty_markers", no_markers)


@pytest.fixture
def _patched_series(monkeypatch):
    """series() dengan agregasi/armada diganti penghitung panggilan."""
    calls = {"rows": 0}

    async def fake_onu_ids(db, user, olt_id, onu_serial):
        return [1, 2]

    async def fake_materialize(db, onu_ids):
        return onu_ids

    async def fake_series_rows(db, kind, start, end, onu_ids, bucket_min,
                               pon=None):
        calls["rows"] += 1
        return list(_ROWS)

    async def fake_fleet(db, onu_ids, rows, width=None):
        return {_TS: 2}, 2

    monkeypatch.setattr(graph_svc, "_is_postgres", lambda db: True)
    monkeypatch.setattr(graph_svc, "_onu_ids", fake_onu_ids)
    monkeypatch.setattr(graph_svc, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(graph_svc, "_series_rows", fake_series_rows)
    monkeypatch.setattr(graph_svc, "_fleet_by_bucket", fake_fleet)
    user = User(id=1, username="uji", full_name="Uji", role="superadmin")
    return calls, user


async def test_series_cache_hit_skips_reaggregation(_patched_series):
    calls, user = _patched_series
    first = await graph_svc.series(object(), user, "traffic", "1d")
    second = await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 1
    assert second.points == first.points
    assert second.points[0].download_bps == 100
    assert second.points[0].onu_total == 2


async def test_series_cache_invalidated_by_history_delete(_patched_series):
    calls, user = _patched_series
    await graph_svc.series(object(), user, "traffic", "1d")
    # Jalur delete_range/purge mengosongkan cache lewat fungsi ini.
    graph_svc._invalidate_stats_counts()
    await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 2


async def test_series_cache_key_separates_range_and_kind(_patched_series):
    calls, user = _patched_series
    await graph_svc.series(object(), user, "traffic", "1d")
    await graph_svc.series(object(), user, "traffic", "1w")
    await graph_svc.series(object(), user, "signal", "1d")
    assert calls["rows"] == 3
    # Pengulangan kunci pertama tetap hit.
    await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 3


async def test_series_cache_expires_after_ttl(_patched_series, monkeypatch):
    calls, user = _patched_series
    await graph_svc.series(object(), user, "traffic", "1d")
    monkeypatch.setattr(graph_svc, "_SERIES_CACHE_TTL_S", -1.0)
    await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 2


async def test_series_cache_not_used_on_fake_session(monkeypatch):
    calls = {"rows": 0}

    async def fake_onu_ids(db, user, olt_id, onu_serial):
        return [1, 2]

    async def fake_materialize(db, onu_ids):
        return onu_ids

    async def fake_series_rows(db, kind, start, end, onu_ids, bucket_min,
                               pon=None):
        calls["rows"] += 1
        return list(_ROWS)

    async def fake_fleet(db, onu_ids, rows, width=None):
        return {_TS: 2}, 2

    monkeypatch.setattr(graph_svc, "_is_postgres", lambda db: False)
    monkeypatch.setattr(graph_svc, "_onu_ids", fake_onu_ids)
    monkeypatch.setattr(graph_svc, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(graph_svc, "_series_rows", fake_series_rows)
    monkeypatch.setattr(graph_svc, "_fleet_by_bucket", fake_fleet)
    user = User(id=1, username="uji", full_name="Uji", role="superadmin")
    await graph_svc.series(object(), user, "traffic", "1d")
    await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 2
    assert graph_svc._series_cache == {}


async def test_series_store_after_invalidation_is_discarded():
    # Hitungan yang dimulai sebelum invalidasi (mis. delete_range
    # meng-commit di tengah agregasi) tidak boleh menyimpan
    # titiknya sesudahnya: generasi lama dibuang (putaran 157).
    generation = graph_svc._cache_generation
    graph_svc._invalidate_stats_counts()
    graph_svc._store_series_points(("traffic", "1d", None, None), [], generation)
    assert graph_svc._series_cache == {}
    graph_svc._store_series_points(
        ("traffic", "1d", None, None), [], graph_svc._cache_generation)
    assert len(graph_svc._series_cache) == 1


async def test_series_dirty_marker_bypasses_cache_hit(_patched_series, monkeypatch):
    calls, user = _patched_series
    await graph_svc.series(object(), user, "traffic", "1d")
    assert calls["rows"] == 1

    async def dirty(db):
        from datetime import UTC, datetime, timedelta
        now = datetime.now(UTC)
        return [("k", {"kinds": ["traffic"],
                       "start": now - timedelta(hours=1),
                       "end": now + timedelta(hours=1),
                       "onu_ids": None})]

    monkeypatch.setattr(graph_svc, "_dirty_markers", dirty)
    await graph_svc.series(object(), user, "traffic", "1d")
    # Penanda bertindih: titik tersimpan tidak disajikan.
    assert calls["rows"] == 2
