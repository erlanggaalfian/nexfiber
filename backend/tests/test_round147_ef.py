"""Putaran 147 area E (kinerja) + F (tes).

E147-1: probe keadaan awal segmen PON (_pon_segments) hanya
menyentuh kandidat "pernah" (ONU berbaris teratribusi PON ini
sebelum akhir rentang), not seluruh armada OLT. Bentuk lama
DISTINCT ON atas cakupan OLT memindai semua entri indeks histori
sebelum start milik ribuan ONU (Postgres 15 server is not punya
skip scan, jadi DISTINCT ON is not berhenti on baris pertama
per ONU) for membuang hampir semuanya: keadaan awal
berpenanda 1 only mungkin for ONU yang baris terakhir
sebelum start-nya teratribusi PON ini, dan ONU semacam itu
pasti termasuk penyumbang pernah. Probe lateral per kandidat
pernah berhenti on baris pertamanya lewat indeks (onu_id, ts),
pola _edge_probe stats. Segmen hasilnya sama persis.

E147-2: seri Graph Data kosong is not membayar pemindaian
armada. _fleet_by_bucket memindai + mengurutkan larik armada
cakupan on cache miss, padahal penyebutnya only dipakai
_points for baris yang ada; cakupan tanpa sampel dalam
rentang (OLT mati melewati rentang) kini menjawab titik kosong
tanpa pemindaian itu, pola yang sama dengan _pon_fleet_by_bucket.

F147: pin cabang tipis jalur seri/segmen yang belum teruji:
lantai cakupan _covered_buckets per bucket historis, _points
bentuk 4-tuple lama, segmen buka-tutup-buka _segments_from_
boundaries, sentuhan tepi bucket _fleet_from_intervals,
_clamp_first_bucket, dan cakupan kosong _uncovered_onu_ids
tanpa statement.

Tes DB di berkas ini wajib dijalankan di server saat deploy
(Postgres tes lokal is not terjangkau -> skip jujur).
"""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, text
from sqlalchemy.dialects import postgresql

from app.core.db import SessionLocal, engine
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as svc

BASE = datetime(2026, 12, 6, tzinfo=UTC)


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect()))


def _flat_params(stmt) -> list:
    compiled = stmt.compile(dialect=postgresql.dialect())
    flat: list = []
    for value in compiled.params.values():
        if isinstance(value, list | tuple):
            flat.extend(value)
        else:
            flat.append(value)
    return flat


def _segment_db(batches):
    """DB palsu _pon_segments: hasil execute per queue urutan
    panggilan (penyumbang rentang bila dihitung, penyumbang
    pernah, keadaan awal, batas, deleted_at)."""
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


# --- E147-1: probe keadaan awal hanya kandidat pernah -------------------------


@pytest.mark.asyncio
async def test_e1471_probe_awal_lateral_hanya_kandidat_pernah():
    start, end = BASE, BASE + timedelta(hours=4)
    t1, t2, t3 = (start + timedelta(hours=h) for h in (1, 2, 3))
    fleet = list(range(1, 101))
    db = _segment_db([
        [5, 6, 7],  # penyumbang pernah
        [(5, start - timedelta(hours=1), 0),
         (7, start - timedelta(hours=2), 1)],  # keadaan awal
        [(5, t1, 1), (5, t3, 0), (6, t2, 1)],  # batas
        [],  # deleted_at
    ])
    segments = await svc._pon_segments(
        db, "raw", (1, 1, []), fleet, start, end, contributors=[5, 6])
    # Statement keadaan awal adalah probe lateral per kandidat
    # pernah: parameternya kandidat pernah saja, anggota armada
    # yang tidak pernah di PON ini (8, 99) tidak ikut, dan tidak
    # ada DISTINCT ON atas cakupan armada.
    initial_sql = _sql(db.stmts[1])
    assert "LATERAL" in initial_sql
    assert "DISTINCT ON" not in initial_sql
    initial_params = _flat_params(db.stmts[1])
    assert {5, 6, 7} <= set(initial_params)
    assert 8 not in initial_params and 99 not in initial_params
    # Segmen sama persis dengan semantik lama.
    assert segments == {
        5: [(t1, t3)],
        6: [(t2, end)],
        7: [(start - timedelta(hours=2), end)],
    }


@pytest.mark.asyncio
async def test_e1471_pindah_keluar_dan_down_tetap_armada():
    start, end = BASE, BASE + timedelta(hours=4)
    t1 = start + timedelta(hours=1)
    # 11 pindah keluar pada t1 (keadaan awal 1, batas 0);
    # 12 down tanpa baris rentang (keadaan awal 1 saja);
    # 13 pernah di PON ini jauh sebelum start tetapi keadaan
    # awalnya 0 dan tanpa baris rentang: bukan kandidat.
    db = _segment_db([
        [11, 12, 13],
        [(11, start - timedelta(hours=3), 1),
         (12, start - timedelta(hours=1), 1),
         (13, start - timedelta(hours=1), 0)],
        [(11, t1, 0)],
        [],
    ])
    segments = await svc._pon_segments(
        db, "raw", (1, 1, []), [11, 12, 13, 14], start, end,
        contributors=[11])
    assert segments == {
        11: [(start - timedelta(hours=3), t1)],
        12: [(start - timedelta(hours=1), end)],
    }
    # Batas hanya kandidat {11, 12}: 13 keadaan awal 0 bukan
    # penyumbang, 14 tidak pernah di PON ini.
    boundary_params = _flat_params(db.stmts[2])
    assert {11, 12} <= set(boundary_params)
    assert 13 not in boundary_params and 14 not in boundary_params


@pytest.mark.asyncio
async def test_e1471_pernah_kosong_tanpa_probe_awal():
    start, end = BASE, BASE + timedelta(hours=4)
    db = _segment_db([[]])  # penyumbang pernah kosong
    segments = await svc._pon_segments(
        db, "raw", (1, 1, []), [8, 9], start, end, contributors=[])
    assert segments == {}
    assert len(db.stmts) == 1
    assert "pon_contrib_scan" in _sql(db.stmts[0])


@pytest.mark.asyncio
async def test_e1471_rollup_pernah_dan_probe_dari_rollup():
    start, end = BASE, BASE + timedelta(hours=4)
    t1 = start + timedelta(hours=1)
    db = _segment_db([
        # Pasangan rentang/pernah rollup satu pindaian
        # (putaran 504): 9 di rentang, 10 hanya pernah.
        [(9, t1), (10, start - timedelta(hours=2))],
        [(9, start - timedelta(hours=1), 0),
         (10, start - timedelta(hours=2), 1)],  # keadaan awal
        [(9, t1, 1)],  # batas
        [],
    ])
    segments = await svc._pon_segments(
        db, "rollup", (1, 1, []), [9, 10, 11], start, end,
        contributors=[])
    # 10 keadaan awal 1 tanpa baris rentang tetap armada bucket
    # terakhir rollup yang mengangkangi akhir rentang.
    assert segments == {
        9: [(t1, end)],
        10: [(start - timedelta(hours=2), end)],
    }
    for stmt in db.stmts[:3]:
        assert "onu_graph_rollup" in _sql(stmt)
    assert "LATERAL" in _sql(db.stmts[1])
    # Filter jenis traffic ikut probe keadaan awal rollup.
    assert "traffic" in _flat_params(db.stmts[1])


@pytest.mark.asyncio
async def test_e1471_warisan_null_ikut_kandidat_pernah():
    start, end = BASE, BASE + timedelta(hours=4)
    # Anggota warisan 21 (slot NULL): penyumbang pernah membaca
    # cabang bercap lalu cabang EXISTS warisan; probe keadaan
    # awal menilai penanda warisan yang sama.
    db = _segment_db([
        [],  # pernah bercap: tidak ada
        [21],  # pernah warisan (EXISTS slot NULL)
        [(21, start - timedelta(hours=1), 1)],  # keadaan awal
        [],  # batas: tidak ada baris rentang
        [],  # deleted_at
    ])
    segments = await svc._pon_segments(
        db, "raw", (1, 1, [21]), [21, 22], start, end,
        contributors=[])
    assert segments == {21: [(start - timedelta(hours=1), end)]}
    initial_sql = _sql(db.stmts[2])
    assert "LATERAL" in initial_sql
    assert "IS NULL" in initial_sql


# --- E147-2: seri kosong tanpa pemindaian armada ------------------------------


@pytest.mark.asyncio
async def test_e1472_seri_kosong_tanpa_pemindaian_armada(monkeypatch):
    calls = []

    async def _onu_ids(db, user, olt_id, onu_serial=None):
        return None

    async def _materialize(db, onu_ids):
        return onu_ids

    async def _series_rows(db, kind, start, end, onu_ids, bucket_min,
                           pon=None):
        return []

    async def _fleet(db, onu_ids, rows, width=None):
        calls.append(rows)
        return {}, 7

    monkeypatch.setattr(svc, "_onu_ids", _onu_ids)
    monkeypatch.setattr(svc, "_materialize_onu_ids", _materialize)
    monkeypatch.setattr(svc, "_series_rows", _series_rows)
    monkeypatch.setattr(svc, "_fleet_by_bucket", _fleet)
    series = await svc.series(None, SimpleNamespace(role="admin"), "traffic", "1d")
    assert series.points == []
    assert calls == []


@pytest.mark.asyncio
async def test_e1472_seri_berisi_tetap_membaca_armada(monkeypatch):
    calls = []
    row = (BASE, Decimal("1000"), Decimal("500"), 3, 3)

    async def _onu_ids(db, user, olt_id, onu_serial=None):
        return None

    async def _materialize(db, onu_ids):
        return onu_ids

    async def _series_rows(db, kind, start, end, onu_ids, bucket_min,
                           pon=None):
        return [row]

    async def _fleet(db, onu_ids, rows, width=None):
        calls.append(rows)
        return {BASE: 4}, 4

    monkeypatch.setattr(svc, "_onu_ids", _onu_ids)
    monkeypatch.setattr(svc, "_materialize_onu_ids", _materialize)
    monkeypatch.setattr(svc, "_series_rows", _series_rows)
    monkeypatch.setattr(svc, "_fleet_by_bucket", _fleet)
    series = await svc.series(None, SimpleNamespace(role="admin"), "traffic", "1d")
    assert calls == [[row]]
    assert len(series.points) == 1
    assert series.points[0].onu_total == 4
    assert series.points[0].download_bps == 1000


# --- F147: pin cabang tipis seri/segmen ---------------------------------------


def test_f147_covered_buckets_lantai_per_bucket_historis():
    rows = [
        (BASE, 1.0, 1.0, 2, 2),  # armada masa itu 4 -> lantai 2 lolos
        (BASE + timedelta(hours=1), 1.0, 1.0, 2, 2),  # armada kini 10
        (BASE + timedelta(hours=2), 1.0, 1.0, 0, 0),  # tanpa terukur
    ]
    by_bucket = {BASE: 4, BASE + timedelta(hours=1): 10,
                 BASE + timedelta(hours=2): 10}
    kept = svc._covered_buckets(rows, 10, by_bucket)
    # Bucket historis penuh pada masanya tidak menjadi celah
    # palsu; bucket di bawah separuh armada masanya gugur;
    # bucket tanpa terukur selalu gugur.
    assert kept == [rows[0]]


def test_f147_covered_buckets_tanpa_armada_taksiran_puncak():
    rows = [
        (BASE, 1.0, 1.0, 4),  # 4-tuple lama: puncak terukur 4
        (BASE + timedelta(hours=1), 1.0, 1.0, 1),
    ]
    kept = svc._covered_buckets(rows)
    assert kept == [rows[0]]
    assert svc._covered_buckets([]) == []


def test_f147_points_bentuk_lama_dan_pembulatan():
    rows = [(BASE, Decimal("1000.9"), Decimal("500.1"), 2)]
    points = svc._points("traffic", rows)
    # Putaran 163: rata-rata traffic dibulatkan (bukan dipotong
    # int() yang bias turun), setengah ke genap seperti histori
    # per-ONU berbucket.
    assert points[0].download_bps == 1001
    assert points[0].upload_bps == 500
    assert points[0].onu_measured == 2
    assert points[0].onu_total == 2
    sig = svc._points("signal", [(BASE, Decimal("-24.567"),
                                  Decimal("-30.001"), 5, 5)])
    assert sig[0].rx_dbm == -24.57
    assert sig[0].olt_rx_dbm == -30.0
    assert sig[0].onu_total == 5


def test_f147_segments_buka_tutup_buka():
    start, end = BASE, BASE + timedelta(hours=6)
    t = [start + timedelta(hours=h) for h in (1, 2, 3, 4)]
    initial = {1: (start - timedelta(hours=1), 1),
               2: (start - timedelta(hours=1), 0)}
    boundaries = {
        # 1: keluar t1, masuk lagi t3 (A->B->A dua segmen).
        1: [(t[0], 0), (t[2], 1)],
        # 2: penanda sama berurutan diabaikan, 0 tanpa segmen
        # terbuka diabaikan, masuk t2 keluar t4.
        2: [(t[0], 0), (t[1], 1), (t[1], 1), (t[3], 0)],
        # 3: tanpa keadaan awal, langsung masuk t2.
        3: [(t[1], 1)],
    }
    segments = svc._segments_from_boundaries(initial, boundaries, end)
    assert segments == {
        1: [(start - timedelta(hours=1), t[0]), (t[2], end)],
        2: [(t[1], t[3])],
        3: [(t[1], end)],
    }


def test_f147_fleet_intervals_sentuh_tepi_bucket():
    width = timedelta(hours=1)
    rows = [(BASE, 1, 1, 1), (BASE + width, 1, 1, 1),
            (BASE + 2 * width, 1, 1, 1)]
    intervals = {
        # Berakhir persis di awal bucket 1: hanya bucket 0.
        1: [(BASE - width, BASE + width)],
        # Mulai persis di akhir bucket 1: bucket 2 saja.
        2: [(BASE + 2 * width, BASE + 3 * width)],
        # Melintasi celah: bucket 0 dan 2, bucket 1 ikut karena
        # segmen menutupi jendelanya walau barisnya ada.
        3: [(BASE, BASE + 3 * width)],
    }
    by_bucket, fleet = svc._fleet_from_intervals(intervals, rows, width)
    assert by_bucket == {BASE: 2, BASE + width: 1, BASE + 2 * width: 2}
    assert fleet == 2


def test_f147_clamp_first_bucket():
    rows = [(BASE - timedelta(minutes=10), 1, 2, 3),
            (BASE + timedelta(minutes=20), 4, 5, 6)]
    clamped = svc._clamp_first_bucket(rows, BASE)
    assert clamped[0] == (BASE, 1, 2, 3)
    assert clamped[1] == rows[1]
    assert svc._clamp_first_bucket([], BASE) == []
    none_first = [(None, 1, 2, 3)]
    assert svc._clamp_first_bucket(none_first, BASE) == none_first
    after = [(BASE + timedelta(minutes=5), 1, 2, 3)]
    assert svc._clamp_first_bucket(after, BASE) == after


@pytest.mark.asyncio
async def test_f147_uncovered_cakupan_kosong_tanpa_statement():
    class Db:
        async def execute(self, stmt):  # pragma: no cover - penjaga
            raise AssertionError("cakupan kosong is not boleh query")

    result = await svc._uncovered_onu_ids(
        Db(), "traffic", BASE, BASE + timedelta(hours=1), [])
    assert result == []


# --- Tes DB server: kesetaraan segmen PON mentah ------------------------------


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _brute_segments(rows_by_onu, pon, start, end, deleted):
    slot, port, legacy = pon

    def flag(onu_id, s, p):
        return 1 if (s == slot and p == port) or (
            s is None and onu_id in legacy) else 0

    initial, boundaries = {}, {}
    for onu_id, rows in rows_by_onu.items():
        ordered = sorted(rows)
        before = [r for r in ordered if r[0] < start]
        if before:
            ts = max(r[0] for r in before)
            initial[onu_id] = (ts, max(
                flag(onu_id, s, p) for t, s, p in before if t == ts))
        prev = None
        for ts, s, p in ordered:
            if not start <= ts < end:
                continue
            fl = flag(onu_id, s, p)
            if prev is None or fl != prev:
                boundaries.setdefault(onu_id, []).append((ts, fl))
            prev = fl
    segments = svc._segments_from_boundaries(initial, boundaries, end)
    for onu_id, deleted_at in deleted.items():
        if onu_id not in segments:
            continue
        capped = [(a, min(b, deleted_at)) for a, b in segments[onu_id]
                  if a < deleted_at]
        if capped:
            segments[onu_id] = capped
        else:
            del segments[onu_id]
    return segments


@pytest.mark.asyncio
async def test_e1471_segmen_pon_db_setara_brute_force():
    if not await _db_up():
        pytest.skip("Postgres tes is not terjangkau lokal")
    suffix = uuid.uuid4().hex[:8]
    start, end = BASE, BASE + timedelta(hours=4)
    h = timedelta(hours=1)
    async with SessionLocal() as db:
        owner = User(username=f"r147o{suffix}", full_name=suffix,
                     password_hash="x", role="admin", is_active=True)
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r147-{suffix}", host="192.0.2.147",
                  vendor="zte", model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id, pon_port_count=2,
                  cli_port=23, snmp_port=161)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1, max_onus=128)
        other = PonPort(olt_id=olt.id, slot=1, port=2, max_onus=128)
        db.add_all([pon, other])
        await db.flush()
        onus = {}
        for name in "ABCDEFG":
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                      serial_number=f"R147{suffix}{name}",
                      status="online")
            db.add(onu)
            onus[name] = onu
        await db.flush()
        onus["E"].deleted_at = start + 2 * h
        # (onu, ts, slot, port): None = cap warisan.
        seed = [
            ("A", start - 2 * h, 1, 1), ("A", start + h, 1, 2),
            ("B", start - h, 1, 1),
            ("C", start + 2 * h, 1, 1),
            ("D", start - 3 * h, 1, 2), ("D", start + timedelta(minutes=30), 1, 1),
            ("D", start + 3 * h, 1, 2),
            ("E", start - h, 1, 1),
            ("F", start - h, 1, 2),
            ("G", start - h, None, None),
        ]
        rows_by_onu = {}
        for name, ts, s, p in seed:
            onu = onus[name]
            db.add(OnuTrafficHistory(
                onu_id=onu.id, sampled_at=ts, in_bps=100, out_bps=50,
                in_octets=1000, out_octets=500, slot=s, port=p))
            rows_by_onu.setdefault(onu.id, []).append((ts, s, p))
        await db.commit()
        try:
            pon_scope = (1, 1, [onus["G"].id])
            olt_ids = [o.id for o in onus.values()]
            segments = await svc._pon_segments(
                db, "raw", pon_scope, olt_ids, start, end)
            expected = _brute_segments(
                rows_by_onu, pon_scope, start, end,
                {onus["E"].id: start + 2 * h})
            assert segments == expected
            assert segments[onus["A"].id] == [(start - 2 * h, start + h)]
            assert onus["F"].id not in segments
        finally:
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(olt_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(olt_ids)))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == olt.id))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
            await db.execute(delete(User).where(User.id == owner.id))
            await db.commit()


@pytest.mark.asyncio
async def test_e1471_awal_rollup_bucket_pindah_pilih_penanda_satu():
    if not await _db_up():
        pytest.skip("Postgres tes is not terjangkau lokal")
    suffix = uuid.uuid4().hex[:8]
    start, end = BASE, BASE + timedelta(hours=4)
    async with SessionLocal() as db:
        owner = User(username=f"r147ro{suffix}", full_name=suffix,
                     password_hash="x", role="admin", is_active=True)
        db.add(owner)
        await db.flush()
        olt = Olt(name=f"r147r-{suffix}", host="192.0.2.148",
                  vendor="zte", model="C320", cli_username="x",
                  cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=owner.id, pon_port_count=1,
                  cli_port=23, snmp_port=161)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1, max_onus=128)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id,
                  serial_number=f"R147R{suffix}", status="online")
        db.add(onu)
        await db.flush()
        # Bucket perpindahan sebelum start: dua baris rollup
        # (onu, hour) sama, posisi PON ini dan posisi lain.
        for s, p in ((1, 1), (1, 2)):
            db.add(OnuGraphRollup(
                onu_id=onu.id, kind="traffic",
                hour_start=start - timedelta(hours=1),
                sum_a=100, n_a=1, sum_b=50, n_b=1, slot=s, port=p))
        await db.commit()
        try:
            segments = await svc._pon_segments(
                db, "rollup", (1, 1, []), [onu.id], start, end)
            assert segments == {
                onu.id: [(start - timedelta(hours=1), end)]}
        finally:
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id == onu.id))
            await db.execute(delete(Onu).where(Onu.id == onu.id))
            await db.execute(delete(PonPort).where(
                PonPort.olt_id == olt.id))
            await db.execute(delete(Olt).where(Olt.id == olt.id))
            await db.execute(delete(User).where(User.id == owner.id))
            await db.commit()
