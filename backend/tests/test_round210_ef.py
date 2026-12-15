"""Putaran 210 backend (rotasi E kinerja + F tes).

E210-1: hitungan stats Graph Data yang dihitung bersamaan
        dengan penghapusan histori tersimpan SESUDAH invalidasi
        penghapusan itu. _stats_counts jalur sinkron tidak
        menangkap generasi cache: pemindaian count dingin
        (~300 ms) yang berjalan selagi delete_range/purge
        commit + _invalidate_stats_counts menyimpan angka
        pra-hapus ke cache yang baru dikosongkan, lalu angka
        basi itu disajikan sebagai segar selama sisa TTL
        300 seconds. Penyegar latar sudah berpenjaga generasi
        (putaran 162/165), jalur sinkron belum. Kini
        _store_stats_count menolak generasi basi seperti
        _store_stats_oldest, dan _stats_counts menangkap
        generasi sebelum menghitung.
E210-2: titik seri tersimpan yang hit-nya terambil sebelum
        sapuan penanda kotor tetap disajikan walau generasi
        bergeser di tengah sapuan itu (penghapusan commit +
        bump generasi mengosongkan cache, tetapi titik di
        tangan is not ikut kosong). Kini hit only disajikan
        bila generasinya masih generasi berjalan sesudah
        sapuan; selain itu hitungan segar yang menjawab.
E210-3: probe sampel sebelumnya sampler traffic (_previous,
        DISTINCT ON per ONU tiap siklus 5-minute time limit per OLT)
        membaca in_octets/out_octets/serial_number/onu_index,
        tetapi indeks ix_onu_traffic_onu_sampled_v2 hanya
        meng-INCLUDE in_bps/out_bps/slot/port: tiap baris
        jendela DISTINCT ON membayar kunjungan heap acak
        for membaca counter baseline delta-nya. Indeks
        kini meng-INCLUDE keempat kolom itu (migrasi
        e2130a000040) sehingga probe index-only.
F210-1: ketiga jalur di atas sebelumnya tanpa tes balapan
        generasi/invalidasi dan tanpa tes cakupan kolom
        probe sampler; tes ini menutupnya dengan sesi palsu
        Postgres tanpa DB.
"""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.models.onu import OnuTrafficHistory
from app.models.user import User
from app.schemas.graph_data import GraphSeriesPoint
from app.services import graph_data_service as svc


class _PgDb:
    """Sesi palsu berdialek Postgres: cache Graph Data hanya
    hidup on sesi Postgres nyata (_is_postgres)."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))


@pytest.fixture(autouse=True)
def _clean_caches():
    svc._invalidate_stats_counts()
    yield
    svc._invalidate_stats_counts()


# --- E210-1: hitungan stats balapan invalidasi tidak tersimpan -----------

async def test_stats_count_balapan_invalidasi_tidak_disimpan(monkeypatch):
    calls = 0

    async def _compute(db, scope_ids, kinds):
        nonlocal calls
        calls += 1
        if calls == 1:
            # Penghapusan histori commit di tengah pemindaian:
            # invalidasi mengosongkan cache + menaikkan generasi
            # sebelum hitungan ini selesai.
            svc._invalidate_stats_counts()
            return {"traffic": 41, "signal": 7}
        return {"traffic": 40, "signal": 6}

    monkeypatch.setattr(svc, "_compute_stats_counts", _compute)
    first = await svc._stats_counts(_PgDb(), None)
    # Angka potret pra-hapus tetap jawaban panggilan ini, tetapi
    # tidak boleh masuk cache yang baru diinvalidasi.
    assert first == {"traffic": 41, "signal": 7}
    assert svc._stats_count_cache == {}
    second = await svc._stats_counts(_PgDb(), None)
    assert second == {"traffic": 40, "signal": 6}
    assert calls == 2
    assert svc._stats_count_cache[("traffic", None)][1] == 40


async def test_stats_count_tanpa_balapan_tetap_tercache(monkeypatch):
    calls = 0

    async def _compute(db, scope_ids, kinds):
        nonlocal calls
        calls += 1
        return {"traffic": 41, "signal": 7}

    monkeypatch.setattr(svc, "_compute_stats_counts", _compute)
    assert await svc._stats_counts(_PgDb(), None) == {
        "traffic": 41, "signal": 7}
    assert await svc._stats_counts(_PgDb(), None) == {
        "traffic": 41, "signal": 7}
    assert calls == 1


def test_store_stats_count_generasi_basi_ditolak():
    svc._store_stats_count(("traffic", None), 41,
                           svc._cache_generation + 1)
    assert svc._stats_count_cache == {}
    svc._store_stats_count(("traffic", None), 41,
                           svc._cache_generation)
    assert svc._stats_count_cache[("traffic", None)][1] == 41


# --- E210-2: hit seri sesudah generasi bergeser tidak disajikan ----------

def _point(bps: int) -> GraphSeriesPoint:
    return GraphSeriesPoint(
        sampled_at=datetime(2026, 12, 9, tzinfo=UTC), download_bps=bps)


async def _series_with_hit(monkeypatch, *, bump_during_scan: bool):
    user = User(id=1, username="root210", full_name="root",
                password_hash="x", role="superadmin")

    async def _onu_ids(db, user, olt_id, onu_serial=None, **kw):
        return None

    async def _materialize(db, onu_ids):
        return None

    async def _scope_key(db, onu_ids):
        return None

    async def _markers(db):
        if bump_during_scan:
            # Penghapusan commit di tengah sapuan penanda:
            # generasi naik + cache kosong, tetapi hit yang
            # sudah terambil tetap di tangan series().
            svc._invalidate_stats_counts()
        return []

    async def _compute(db, kind, onu_ids, start, end, bucket_min):
        return [_point(99)]

    monkeypatch.setattr(svc, "_onu_ids", _onu_ids)
    monkeypatch.setattr(svc, "_materialize_onu_ids", _materialize)
    monkeypatch.setattr(svc, "_fleet_scope_key", _scope_key)
    monkeypatch.setattr(svc, "_dirty_markers", _markers)
    monkeypatch.setattr(svc, "_compute_series_points", _compute)
    key = ("traffic", "1d", None,
           svc._floor_bucket(datetime.now(UTC)))
    svc._store_series_points(key, [_point(11)], svc._cache_generation)
    return await svc.series(_PgDb(), user, "traffic", "1d")


async def test_series_hit_generasi_bergeser_hitung_ulang(monkeypatch):
    result = await _series_with_hit(monkeypatch, bump_during_scan=True)
    assert [p.download_bps for p in result.points] == [99]


async def test_series_hit_tanpa_balapan_tetap_disajikan(monkeypatch):
    result = await _series_with_hit(monkeypatch, bump_during_scan=False)
    assert [p.download_bps for p in result.points] == [11]


# --- E210-3: indeks probe sampler menutup kolom _previous ----------------

def test_indeks_traffic_menutup_kolom_previous_sampler():
    indexes = {ix.name: ix for ix in OnuTrafficHistory.__table__.indexes}
    index = indexes["ix_onu_traffic_onu_sampled_v2"]
    assert [c.name for c in index.columns] == ["onu_id", "sampled_at"]
    # Kolom persis yang dipilih _previous (onu_traffic_history_
    # service): tanpa octet + identitas serial-posisi di INCLUDE,
    # DISTINCT ON sampler membayar heap fetch per baris jendela.
    include = set(index.dialect_options["postgresql"]["include"])
    assert {"in_octets", "out_octets", "serial_number", "onu_index",
            "slot", "port"} <= include
    # Kolom histori per-ONU lama tetap tertutup indeks yang sama.
    assert {"in_bps", "out_bps"} <= include


def test_migrasi_040_satu_head_dan_rantai():
    import re
    from pathlib import Path

    revisions, downs = {}, set()
    for path in Path("alembic/versions").glob("*.py"):
        text = path.read_text()
        rev = re.search(r'^revision[^\n]*=\s*["\']([^"\']+)', text, re.M)
        down = re.search(r'^down_revision[^\n]*=\s*["\']([^"\']+)',
                         text, re.M)
        if rev:
            revisions[rev.group(1)] = down.group(1) if down else None
        if down:
            downs.add(down.group(1))
    assert set(revisions) - downs == {"e2130a000085"}  # head indeks nama speed profile ASCII putaran 676
    assert revisions["e2130a000040"] == "e2130a000039"
