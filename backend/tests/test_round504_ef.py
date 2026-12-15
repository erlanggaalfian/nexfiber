"""Putaran 504 area E (kinerja) + F (tes).

Segmen armada PON Graph Data menilai penyumbang rentang dan
penyumbang pernah (sejak epoch) dengan dua loose index scan
bercap yang identik: probe-nya sama-sama membaca sampel
terakhir per ONU bercap PON ini sebelum akhir rentang, hanya
saringan ts >= start yang berbeda, dan cabang warisan slot
NULL membayar dua probe EXISTS yang sama. Bentuk pasangan
membaca cap waktu sampel terakhir itu sekali lalu menurunkan
kedua himpunan, jadi satu muat grafik PON tidak memindai
penyumbang yang sama dua kali.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy.dialects import postgresql

from app.models.onu import OnuTrafficHistory
from app.services import graph_data_service as svc

BASE = datetime(2026, 12, 6, tzinfo=UTC)


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


def _segment_db(batches):
    class _Rows:
        def __init__(self, rows):
            self._rows = list(rows)

        def __iter__(self):
            return iter(self._rows)

        def scalars(self):
            rows = self._rows
            return SimpleNamespace(all=lambda: list(rows))

        def all(self):
            return list(self._rows)

    class Db:
        def __init__(self):
            self._batches = list(batches)
            self.stmts = []

        async def execute(self, stmt):
            self.stmts.append(stmt)
            return _Rows(self._batches.pop(0) if self._batches else [])

    return Db()


@pytest.mark.asyncio
async def test_pasangan_penyumbang_satu_pindaian_bercap_dan_warisan():
    start, end = BASE, BASE + timedelta(days=2)
    # Bercap: sampel terakhir 5 dan 999 di dalam rentang, 7
    # sebelum rentang. Warisan: 8 di dalam rentang, 9 hanya
    # pernah. 999 di luar cakupan OLT dibuang dari keduanya.
    db = _segment_db([
        [(5, start + timedelta(hours=1)), (7, start - timedelta(hours=1)),
         (999, start + timedelta(hours=2))],
        [(8, True), (9, False)],
    ])
    in_range, ever = await svc._pon_contributors_pair(
        db, OnuTrafficHistory, OnuTrafficHistory.sampled_at,
        start, end, (2, 6, [8, 9]), [5, 7, 8, 9, 10])
    assert in_range == [5, 8]
    assert ever == [5, 7, 8, 9]
    # Satu loose scan bercap + satu probe warisan, bukan dua
    # pasang untuk rentang dan pernah.
    assert len(db.stmts) == 2
    assert "with recursive" in _sql(db.stmts[0])
    assert "exists" in _sql(db.stmts[1])
    assert "slot is null" in _sql(db.stmts[1])


@pytest.mark.asyncio
async def test_segmen_pon_mentah_tanpa_penyumbang_satu_pindaian():
    start, end = BASE, BASE + timedelta(hours=4)
    t1, t2, t3 = (start + timedelta(hours=h) for h in (1, 2, 3))
    db = _segment_db([
        # Pasangan penyumbang: 5, 6 di rentang, 7 hanya pernah.
        [(5, t1), (6, t2), (7, start - timedelta(hours=2))],
        [(5, start - timedelta(hours=1), 0),
         (7, start - timedelta(hours=2), 1)],
        [(5, t1, 1), (5, t3, 0), (6, t2, 1)],
        [],
    ])
    segments = await svc._pon_segments(
        db, "raw", (1, 1, []), list(range(1, 101)), start, end)
    assert segments == {
        5: [(t1, t3)],
        6: [(t2, end)],
        7: [(start - timedelta(hours=2), end)],
    }
    # Pasangan, keadaan awal, batas, deleted_at: tidak ada
    # loose scan kedua untuk himpunan pernah.
    assert len(db.stmts) == 4
    assert sum("pon_contrib_scan" in _sql(s) for s in db.stmts) == 1


@pytest.mark.asyncio
async def test_segmen_pon_rollup_satu_pindaian_pasangan():
    start, end = BASE, BASE + timedelta(hours=4)
    t1 = start + timedelta(hours=1)
    db = _segment_db([
        [(9, t1), (10, start - timedelta(hours=2))],
        [(9, start - timedelta(hours=1), 0),
         (10, start - timedelta(hours=2), 1)],
        [(9, t1, 1)],
        [],
    ])
    segments = await svc._pon_segments(
        db, "rollup", (1, 1, []), [9, 10, 11], start, end,
        contributors=[])
    assert segments == {
        9: [(t1, end)],
        10: [(start - timedelta(hours=2), end)],
    }
    assert len(db.stmts) == 4
    assert sum("pon_contrib_scan" in _sql(s) for s in db.stmts) == 1
    for stmt in db.stmts[:3]:
        assert "onu_graph_rollup" in _sql(stmt)


@pytest.mark.asyncio
async def test_segmen_pon_pernah_pasokan_tidak_memindai_lagi():
    start, end = BASE, BASE + timedelta(hours=4)
    t1 = start + timedelta(hours=1)
    # Jalur pon_traffic_series sudah menghitung pasangan
    # mentah sekali: segmen mentah memakai pernah pasokan itu
    # tanpa loose scan/EXISTS kedua.
    db = _segment_db([
        [(7, start - timedelta(hours=2), 1)],
        [(5, t1, 1)],
        [],
    ])
    segments = await svc._pon_segments(
        db, "raw", (1, 1, []), [5, 7], start, end,
        contributors=[5], ever=[5, 7])
    assert segments == {
        5: [(t1, end)],
        7: [(start - timedelta(hours=2), end)],
    }
    assert len(db.stmts) == 3
    assert not any("pon_contrib_scan" in _sql(s) for s in db.stmts)
