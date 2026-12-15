"""Putaran 343 backend E/F.

E343-1: jalur seri Graph Data membayar bacaan settings berulang
untuk keadaan yang sama. Cache miss tetap membaca epoch DB sekali
sebelum menilai hit yang tidak ada, lalu _series_bracket membaca
penanda kotor dan epoch dalam dua statement terpisah, dan kurung
itu dibaca dua kali per hitungan segar: tiga round trip settings
yang bisa dihemat per seri miss, satu per seri hit. Penanda kotor
dan epoch sama-sama baris settings, jadi satu statement
mengembalikan keduanya dari potret yang sama; epoch hanya dibaca
bila ada hit segar yang benar-benar dinilai. Pemeriksaan epoch
ulang sesudah sapuan penanda pada jalur hit dipertahankan persis
(penjaga balapan hapus putaran 210/328).

F343-1: reset cache terpusat conftest mengosongkan cache Graph
Data tetapi melewatkan dict epoch sampingnya (putaran 328/331)
dan cache pencocokan rute middleware (putaran 340). Epoch samping
basi bertahan lintas tes: entri cache yang disisipkan tes
berikutnya tanpa epoch dinilai terhadap epoch tes sebelumnya
sehingga hit sah ditolak bergantung urutan suite, persis kelas
flake yang reset terpusat putaran 57/186/225 dibuat untuk
menutupnya. Cache rute basi sama: rute yang dipalsukan tes
sebelumnya bisa menjawab pencocokan tes berikutnya.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from app import main
from app.models.user import User
from app.services import graph_data_service as gd


class _Rows:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return list(self._rows)


class _PgDb:
    """Sesi Postgres semu: execute menjawab baris settings sesuai
    parameter statement-nya, scalar menjawab epoch jalur lama.
    Menghitung statement supaya jumlah round trip terukur."""

    bind = SimpleNamespace(dialect=SimpleNamespace(name="postgresql"))
    sync_session = object()

    def __init__(self, marker_value):
        self.statements = 0
        self._marker_value = marker_value

    async def execute(self, stmt):
        self.statements += 1
        params = stmt.compile().params.values()
        rows = [(gd.DIRTY_PREFIX + "uji", self._marker_value)]
        if gd.GRAPH_EPOCH_KEY in params:
            rows.append((gd.GRAPH_EPOCH_KEY, {"epoch": 7}))
        return _Rows(rows)

    async def scalar(self, _stmt):
        self.statements += 1
        return {"epoch": 7}


def _marker():
    now = datetime.now(UTC)
    return {"kinds": ["traffic"],
            "start": (now - timedelta(hours=1)).isoformat(),
            "end": (now + timedelta(hours=1)).isoformat(),
            "onu_ids": None}


async def test_e343_1_series_bracket_satu_statement_settings():
    db = _PgDb(_marker())
    now = datetime.now(UTC)
    generation, epoch, keys = await gd._series_bracket(
        db, "traffic", now - timedelta(hours=2),
        now + timedelta(hours=2), None)
    assert epoch == 7
    assert keys == frozenset({gd.DIRTY_PREFIX + "uji"})
    assert generation == gd._cache_generation
    # Penanda kotor + epoch satu statement, bukan dua.
    assert db.statements == 1


async def test_e343_1_series_bracket_epoch_rusak_jadi_nol():
    # Baris epoch rusak dinilai 0 seperti _setting_epoch lama,
    # penanda tetap terbaca dari statement yang sama.
    db = _PgDb(_marker())
    real_execute = db.execute

    async def execute(stmt):
        result = await real_execute(stmt)
        rows = [(k, {"epoch": "rusak"} if k == gd.GRAPH_EPOCH_KEY else v)
                for k, v in result.all()]
        return _Rows(rows)

    db.execute = execute
    now = datetime.now(UTC)
    _generation, epoch, keys = await gd._series_bracket(
        db, "traffic", now - timedelta(hours=2),
        now + timedelta(hours=2), None)
    assert epoch == 0
    assert keys == frozenset({gd.DIRTY_PREFIX + "uji"})
    assert db.statements == 1


async def test_e343_1_series_miss_tidak_membaca_epoch_hit(monkeypatch):
    # Cache kosong: tidak ada hit yang dinilai, jadi epoch jalur
    # hit tidak boleh dibaca. Epoch hanya dari dua kurung
    # _series_bracket (sebelum dan sesudah hitungan).
    calls = {"epoch": 0, "rows": 0}
    ts = datetime(2026, 12, 12, 4, 30, tzinfo=UTC)

    async def fake_onu_ids(db, user, olt_id, onu_serial):
        return [1, 2]

    async def fake_materialize(db, onu_ids):
        return onu_ids

    async def fake_series_rows(db, kind, start, end, onu_ids,
                               bucket_min, pon=None):
        calls["rows"] += 1
        return [(ts, 100.0, 50.0, 2, 2)]

    async def fake_fleet(db, onu_ids, rows, width=None):
        return {ts: 2}, 2

    async def no_markers(db):
        return []

    real_epoch = gd._graph_epoch

    async def counting_epoch(db):
        calls["epoch"] += 1
        return await real_epoch(db)

    monkeypatch.setattr(gd, "_is_postgres", lambda db: True)
    monkeypatch.setattr(gd, "_onu_ids", fake_onu_ids)
    monkeypatch.setattr(gd, "_materialize_onu_ids", fake_materialize)
    monkeypatch.setattr(gd, "_series_rows", fake_series_rows)
    monkeypatch.setattr(gd, "_fleet_by_bucket", fake_fleet)
    monkeypatch.setattr(gd, "_dirty_markers", no_markers)
    monkeypatch.setattr(gd, "_graph_epoch", counting_epoch)
    user = User(id=1, username="uji343", full_name="Uji",
                role="superadmin")
    result = await gd.series(object(), user, "traffic", "1d")
    assert result.points[0].download_bps == 100
    assert calls["rows"] == 1
    assert calls["epoch"] == 2


def test_f343_1_reset_conftest_mengosongkan_epoch_samping_dan_rute():
    from conftest import reset_module_caches

    gd._series_cache_epoch[("traffic", "1d", None, None)] = 11
    gd._stats_count_epoch[("traffic", None)] = 12
    gd._stats_oldest_epoch[("traffic", None)] = 13
    main._MATCHED_ROUTE_CACHE[(1, "GET", "/api/uji343")] = None
    main._ROUTE_QUERY_PARAMS_CACHE[1] = frozenset({"uji"})
    main._ROUTE_REQUIRES_AUTH_CACHE[1] = True
    reset_module_caches()
    assert gd._series_cache_epoch == {}
    assert gd._stats_count_epoch == {}
    assert gd._stats_oldest_epoch == {}
    assert main._MATCHED_ROUTE_CACHE == {}
    assert main._ROUTE_QUERY_PARAMS_CACHE == {}
    assert main._ROUTE_REQUIRES_AUTH_CACHE == {}
