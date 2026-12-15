"""Putaran 174 (rotasi E kinerja + F tes).

E174-1: penghangat seri armada Graph Data. Agregasi seri
cakupan penuh membayar pemindaian rollup ~0,5-1,1 seconds per
(jenis, rentang) on cache miss (terukur produksi
2026-12-08: 8 kombinasi 669-1.074 ms panggilan pertama,
8-20 ms hit), jadi kunjungan Graph Data pertama after TTL
60 seconds lewat selalu menunggu agregasi itu. Penghangat latar
menyegarkan 8 kombinasi cakupan armada sebelum TTL lewat;
seri ter-scope tetap menghitung atas permintaan. Tes ini
menjaga kontraknya tanpa basis data: semua kombinasi terisi
di bawah kunci yang sama dengan permintaan series(), entri
segar dilewati, entri tua disegarkan, hasil sesudah
invalidasi dibuang, kegagalan satu kombinasi tidak
menghentikan lain, tepi bucket berikutnya ikut dihangatkan,
dan titik hangat disajikan series() tanpa agregasi ulang
kecuali penanda kotor memblokirnya.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from app.models.user import User
from app.services import graph_data_service as graph_svc

_TS = datetime(2026, 12, 8, 4, 30, tzinfo=UTC)
_NOW = datetime(2026, 12, 8, 4, 10, tzinfo=UTC)
_EDGE = graph_svc._floor_bucket(_NOW)


class _FixedDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 12, 8, 4, 10, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _clean_series_cache():
    graph_svc._series_cache.clear()
    # Gerbang permintaan putaran 324: penghangat hanya
    # memelihara kombinasi yang diminta; tes kontrak
    # penghangat ini menyatakan semua kombinasi diminta.
    for kind in graph_svc.MODELS:
        for range_key in graph_svc.RANGES:
            graph_svc._note_series_demand(kind, range_key)
    yield
    graph_svc._series_cache.clear()


@pytest.fixture(autouse=True)
def _fixed_now(monkeypatch):
    monkeypatch.setattr(graph_svc, "datetime", _FixedDatetime)


class _WarmDb:
    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


def _factory():
    return _WarmDb()


def _fleet_keys(edge=_EDGE):
    return {(kind, range_key, None, edge)
            for kind in graph_svc.MODELS for range_key in graph_svc.RANGES}


@pytest.fixture
def _counting_compute(monkeypatch):
    calls: list[tuple[str, object]] = []

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        calls.append((kind, onu_ids))
        return ["titik"]

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    return calls


# --- E174-1: penghangat seri armada ---------------------------------------


async def test_penghangat_mengisi_semua_kombinasi_armada(_counting_compute):
    await graph_svc._warm_series_once(session_factory=_factory)
    assert len(_counting_compute) == 8
    assert all(onu_ids is None for _kind, onu_ids in _counting_compute)
    assert set(graph_svc._series_cache) == _fleet_keys()


async def test_penghangat_melewati_entri_segar(_counting_compute):
    for key in _fleet_keys():
        graph_svc._store_series_points(
            key, ["lama"], graph_svc._cache_generation)
    await graph_svc._warm_series_once(session_factory=_factory)
    assert _counting_compute == []


async def test_penghangat_menyegarkan_hanya_entri_tua(_counting_compute):
    for key in _fleet_keys():
        graph_svc._store_series_points(
            key, ["lama"], graph_svc._cache_generation)
    tua = ("signal", "1m", None, _EDGE)
    ts, generation, _points = graph_svc._series_cache[tua]
    graph_svc._series_cache[tua] = (
        ts - graph_svc._SERIES_WARM_REFRESH_AGE_S - 5, generation, ["lama"])
    await graph_svc._warm_series_once(session_factory=_factory)
    assert _counting_compute == [("signal", None)]
    assert graph_svc._series_cache[tua][2] == ["titik"]


async def test_penghangat_tidak_menyimpan_sesudah_invalidasi(monkeypatch):
    async def invalidating_compute(db, kind, onu_ids, start, end, bucket_min):
        # Penghapusan histori meng-commit di tengah hitungan:
        # generasi bergeser, titik hasil hitungan ini basi.
        graph_svc._invalidate_stats_counts()
        return ["titik"]

    monkeypatch.setattr(
        graph_svc, "_compute_series_points", invalidating_compute)
    await graph_svc._warm_series_once(session_factory=_factory)
    assert graph_svc._series_cache == {}


async def test_penghangat_kegagalan_satu_kombinasi_tidak_menghentikan_lain(
        monkeypatch):
    async def flaky_compute(db, kind, onu_ids, start, end, bucket_min):
        if kind == "signal" and bucket_min == 720:
            raise RuntimeError("agregasi gagal")
        return ["titik"]

    monkeypatch.setattr(graph_svc, "_compute_series_points", flaky_compute)
    await graph_svc._warm_series_once(session_factory=_factory)
    assert set(graph_svc._series_cache) == _fleet_keys() - {
        ("signal", "1m", None, _EDGE)}


def test_tepi_hangat_berikutnya_hanya_dekat_pergeseran():
    assert graph_svc._series_warm_edges(_NOW) == [_EDGE]
    dekat = datetime(2026, 12, 8, 4, 29, 30, tzinfo=UTC)
    assert graph_svc._series_warm_edges(dekat) == [
        _EDGE, _EDGE + graph_svc.ROLLUP_BUCKET]
    jauh = datetime(2026, 12, 8, 4, 28, 0, tzinfo=UTC)
    assert graph_svc._series_warm_edges(jauh) == [_EDGE]


async def test_penghangat_mengisi_kunci_tepi_berikutnya(
        _counting_compute, monkeypatch):
    class _EdgeDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 8, 4, 29, 30, tzinfo=UTC)

    monkeypatch.setattr(graph_svc, "datetime", _EdgeDatetime)
    await graph_svc._warm_series_once(session_factory=_factory)
    # Satu hitungan per kombinasi melayani kedua kunci tepi.
    assert len(_counting_compute) == 8
    assert set(graph_svc._series_cache) == _fleet_keys() | _fleet_keys(
        _EDGE + graph_svc.ROLLUP_BUCKET)


async def test_penghangat_sesi_non_postgres_melewati(_counting_compute):
    class _SqliteDb(_WarmDb):
        bind = SimpleNamespace(dialect=SimpleNamespace(name="sqlite"))

    await graph_svc._warm_series_once(session_factory=_SqliteDb)
    assert _counting_compute == []
    assert graph_svc._series_cache == {}


async def test_seri_memakai_titik_hangat_tanpa_agregasi(monkeypatch):
    compute_calls = {"n": 0}

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        compute_calls["n"] += 1
        return graph_svc._points(
            kind, [(_TS, 100.0, 50.0, 2, 2)], 2, {_TS: 2})

    async def fake_rows(db, kind, start, end, onu_ids, bucket_min, pon=None):
        raise AssertionError("agregasi langsung is not boleh berjalan")

    async def fake_onu_ids(db, user, olt_id, onu_serial):
        return None

    async def fake_materialize(db, onu_ids):
        return onu_ids

    async def no_markers(db):
        return []

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    monkeypatch.setattr(graph_svc, "_series_rows", fake_rows)
    monkeypatch.setattr(graph_svc, "_onu_ids", fake_onu_ids)
    monkeypatch.setattr(graph_svc, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(graph_svc, "_dirty_markers", no_markers)
    await graph_svc._warm_series_once(session_factory=_factory)
    assert compute_calls["n"] == 8
    user = User(id=1, username="uji", full_name="Uji", role="superadmin")
    result = await graph_svc.series(_WarmDb(), user, "traffic", "1d")
    assert compute_calls["n"] == 8
    assert result.points[0].download_bps == 100
    assert result.points[0].onu_total == 2


async def test_titik_hangat_tidak_disajikan_saat_penanda_kotor(monkeypatch):
    compute_calls = {"n": 0}

    async def fake_compute(db, kind, onu_ids, start, end, bucket_min):
        compute_calls["n"] += 1
        return graph_svc._points(
            kind, [(_TS, 100.0, 50.0, 2, 2)], 2, {_TS: 2})

    async def fake_onu_ids(db, user, olt_id, onu_serial):
        return None

    async def fake_materialize(db, onu_ids):
        return onu_ids

    async def dirty(db):
        return [("k", {"kinds": ["traffic"],
                       "start": _NOW - timedelta(hours=1),
                       "end": _NOW + timedelta(hours=1),
                       "onu_ids": None})]

    monkeypatch.setattr(graph_svc, "_compute_series_points", fake_compute)
    monkeypatch.setattr(graph_svc, "_onu_ids", fake_onu_ids)
    monkeypatch.setattr(graph_svc, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(graph_svc, "_dirty_markers", dirty)
    await graph_svc._warm_series_once(session_factory=_factory)
    assert compute_calls["n"] == 8
    user = User(id=1, username="uji", full_name="Uji", role="superadmin")
    await graph_svc.series(_WarmDb(), user, "traffic", "1d")
    # Penanda bertindih: titik hangat tidak disajikan, agregasi
    # langsung yang menjawab (gerbang rollup jatuh ke mentah).
    assert compute_calls["n"] == 9


async def test_penghangat_start_stop_idempoten(monkeypatch):
    calls = {"warm": 0, "stats": 0}

    async def warm_stub():
        calls["warm"] += 1

    async def stats_stub():
        calls["stats"] += 1

    monkeypatch.setattr(graph_svc, "_warm_series_once", warm_stub)
    monkeypatch.setattr(graph_svc, "_refresh_stats_once", stats_stub)
    monkeypatch.setattr(graph_svc, "_SERIES_WARM_INTERVAL_S", 60.0)
    monkeypatch.setattr(graph_svc, "_STATS_REFRESH_INTERVAL_S", 60.0)
    graph_svc.start_stats_refresher()
    warmer = graph_svc._series_warmer_task
    graph_svc.start_stats_refresher()
    assert graph_svc._series_warmer_task is warmer
    await asyncio.sleep(0.05)
    assert calls["warm"] >= 1
    await graph_svc.stop_stats_refresher()
    assert graph_svc._series_warmer_task is None
    assert graph_svc._stats_refresher_task is None
    assert warmer.done()


# --- F174: kontrak _compute_series_points ----------------------------------


async def test_compute_seri_kosong_melewati_pemindaian_armada(monkeypatch):
    fleet_calls = {"n": 0}

    async def fake_rows(db, kind, start, end, onu_ids, bucket_min, pon=None):
        return []

    async def fake_fleet(db, onu_ids, rows, width=None):
        fleet_calls["n"] += 1
        return {}, 0

    monkeypatch.setattr(graph_svc, "_series_rows", fake_rows)
    monkeypatch.setattr(graph_svc, "_fleet_by_bucket", fake_fleet)
    points = await graph_svc._compute_series_points(
        object(), "traffic", None, _NOW - timedelta(hours=24), _NOW, 30)
    assert points == []
    assert fleet_calls["n"] == 0


async def test_compute_seri_memakai_lebar_bucket_eksplisit(monkeypatch):
    widths = []

    async def fake_rows(db, kind, start, end, onu_ids, bucket_min, pon=None):
        return [(_TS, 100.0, 50.0, 2, 2)]

    async def fake_fleet(db, onu_ids, rows, width=None):
        widths.append(width)
        return {_TS: 2}, 2

    monkeypatch.setattr(graph_svc, "_series_rows", fake_rows)
    monkeypatch.setattr(graph_svc, "_fleet_by_bucket", fake_fleet)
    points = await graph_svc._compute_series_points(
        object(), "traffic", None, _NOW - timedelta(hours=720), _NOW, 720)
    assert widths == [timedelta(minutes=720)]
    assert points[0].download_bps == 100
    assert isinstance(points[0].download_bps, int)
