"""Putaran 255 (E kinerja, F tes): pengirisan jendela seri Graph Data
per bucket.

Agregasi dua tingkat seri armada membayar transisi agregat per grup
(bucket, ONU) di satu backend (terukur produksi 2026-12-10: traffic
1d 416 ms, signal 2d 840 ms). _run_series_path mengiris jendela pada
tepi kisi bucket menjadi subrentang yang dihitung sejajar pada sesi
terpisah. Tes ini membuktikan: (1) subrentang mempartisi jendela
persis pada kisi date_bin, (2) kelayakan pengirisan menolak PON,
cakupan kecil, dan sesi ber-perubahan-belum-commit, (3) baris hasil
irisan identik dengan baris jalur tunggal pada DB nyata — termasuk
baris posisi PON ganda satu (bucket, ONU) yang wajib digabung
tingkat dalam, dan (4) tiga bug 2026-12-02 tidak regresi pada jalur
ini (lebar bucket timedelta selaras EPOCH, bps titik berupa int).
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuTrafficHistory
from app.models.user import User
from app.services import graph_data_service as svc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- _slice_windows: partisi kisi bucket ---

def test_slice_windows_partition_window_on_bucket_grid():
    end = datetime(2026, 12, 10, 2, 47, tzinfo=UTC)
    start = end - timedelta(hours=24)
    windows = svc._slice_windows(start, end, 30)
    assert windows is not None and len(windows) == svc._SERIES_SLICES
    # Partisi persis: mulai di start, berakhir di end, tanpa celah.
    assert windows[0][0] == start
    assert windows[-1][1] == end
    for (_, prev_end), (next_start, _) in zip(windows, windows[1:]):
        assert prev_end == next_start
    # Tepi irisan sesudah yang pertama selaras kisi date_bin 30 menit
    # dari EPOCH: tidak ada bucket yang membelah dua irisan.
    width = timedelta(minutes=30)
    for edge, _ in windows[1:]:
        assert (edge - svc.EPOCH) % width == timedelta(0)


def test_slice_windows_bucket_widths_and_small_windows():
    end = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    # 1m: bucket 720 menit, 60 bucket -> teriris pada kisi 720.
    windows = svc._slice_windows(end - timedelta(hours=720), end, 720)
    assert windows is not None
    width = timedelta(minutes=720)
    for edge, _ in windows[1:]:
        assert (edge - svc.EPOCH) % width == timedelta(0)
    # Jendela berbucket sedikit tidak diiris.
    assert svc._slice_windows(end - timedelta(hours=4), end, 30) is None
    assert svc._slice_windows(end - timedelta(hours=24), end, 720) is None


# --- _series_slicing_ok: gerbang kelayakan ---

class _FakeSync:
    new = dirty = deleted = frozenset()


class _FakeDb:
    sync_session = _FakeSync()


def test_slicing_ok_gates(monkeypatch):
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)
    db = _FakeDb()
    assert svc._series_slicing_ok(db, None, None) is True
    assert svc._series_slicing_ok(db, list(range(1000)), None) is True
    # Cakupan kecil selektif indeks: tidak diiris.
    assert svc._series_slicing_ok(db, [1, 2], None) is False
    # Seri PON tidak pernah diiris (penyebut dari sumber barisnya).
    assert svc._series_slicing_ok(db, None, (1, 1, [1])) is False
    # Subquery cakupan (bukan daftar termaterialisasi): tidak diiris.
    assert svc._series_slicing_ok(db, object(), None) is False
    # Sesi non-Postgres (fake tes): tidak diiris.
    monkeypatch.setattr(svc, "_is_postgres", lambda db: False)
    assert svc._series_slicing_ok(db, None, None) is False
    # Fake ber-dialect Postgres semu tanpa sync_session (pola
    # _SeriesDb round37): tidak diiris, sesi SessionLocal
    # sungguhan tidak boleh terbuka dari fake.
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)
    assert svc._series_slicing_ok(object(), None, None) is False


def test_slicing_ok_rejects_uncommitted_session(monkeypatch):
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)

    class DirtySync:
        new = {object()}
        dirty = deleted = frozenset()

    class DirtyDb:
        sync_session = DirtySync()

    # Sesi irisan tidak melihat tulisan belum commit sesi pemanggil.
    assert svc._series_slicing_ok(DirtyDb(), None, None) is False


# --- Dispatch pengirisan tanpa DB: sesi irisan + gabungan berurutan ---

async def test_run_series_path_dispatches_slices_and_concatenates(monkeypatch):
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)
    import app.core.db as core_db

    opened = []

    class _SliceSession:
        async def __aenter__(self):
            opened.append(self)
            return self

        async def __aexit__(self, *exc):
            return False

    monkeypatch.setattr(core_db, "SessionLocal", lambda: _SliceSession())
    seen = []

    async def fake_path(sdb, s, e):
        seen.append((sdb, s, e))
        return [(s, 1.0, 2.0, 3, 3)]

    end = datetime(2026, 12, 10, 2, 47, tzinfo=UTC)
    start = end - timedelta(hours=24)
    rows = await svc._run_series_path(
        _FakeDb(), "traffic", start, end, None, 30, None, fake_path)
    windows = svc._slice_windows(start, end, 30)
    assert len(opened) == len(windows)
    assert sorted((s, e) for _, s, e in seen) == windows
    # Gabungan mengikuti urutan subrentang, bukan urutan selesai.
    assert [r[0] for r in rows] == [w[0] for w in windows]
    # Sesi pemanggil tidak dipakai ulang untuk irisan.
    assert all(sdb is not None and isinstance(sdb, _SliceSession)
               for sdb, _, _ in seen)


async def test_run_series_path_falls_back_to_single_call(monkeypatch):
    monkeypatch.setattr(svc, "_is_postgres", lambda db: True)
    calls = []

    async def fake_path(sdb, s, e):
        calls.append((sdb, s, e))
        return [(s, 1.0, 2.0, 3, 3)]

    end = datetime(2026, 12, 10, 2, 47, tzinfo=UTC)
    start = end - timedelta(hours=24)
    db = _FakeDb()
    # Cakupan kecil: satu panggilan pada sesi pemanggil.
    rows = await svc._run_series_path(
        db, "traffic", start, end, [1, 2], 30, None, fake_path)
    assert calls == [(db, start, end)]
    assert len(rows) == 1


# --- Kesetaraan baris teriris vs tunggal pada DB nyata ---

async def _seed(tag: str):
    """Admin + OLT + 2 ONU + sampel traffic 48 jam tiap 30 menit,
    ter-commit (sesi irisan membaca sesi terpisah)."""
    base = (datetime.now(UTC) - timedelta(days=3)).replace(
        minute=0, second=0, microsecond=0)
    async with SessionLocal() as db:
        admin = User(username=f"r255_{tag}", full_name=tag,
                     password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r255_{tag}", host="192.0.2.20", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16, cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in (1, 2):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R255{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        for idx, onu in enumerate(onus):
            for step in range(96):  # 48 jam, tiap 30 menit
                at = base + timedelta(minutes=30 * step)
                in_bps = 1_000_000 + idx * 100_000 + step * 1_000
                db.add(OnuTrafficHistory(
                    onu_id=onu.id, in_octets=1, out_octets=2,
                    in_bps=in_bps, out_bps=in_bps // 2, sampled_at=at))
        await db.commit()
    return admin, olt, onus, base


async def _cleanup(admin, olt, onus):
    async with SessionLocal() as db:
        onu_ids = [o.id for o in onus]
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == admin.id))
        await db.execute(delete(OnuGraphRollup).where(
            OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


def _assert_rows_equal(single_rows, sliced_rows):
    assert len(single_rows) == len(sliced_rows)
    assert [r[0] for r in sliced_rows] == sorted(r[0] for r in sliced_rows)
    for single, sliced in zip(single_rows, sliced_rows):
        assert single[0] == sliced[0]
        assert single[3] == sliced[3]  # cakupan ONU terukur sama
        assert single[4] == sliced[4]  # total ONU bucket sama
        for a, b in ((single[1], sliced[1]), (single[2], sliced[2])):
            if a is None:
                assert b is None
            else:
                assert float(a) == pytest.approx(float(b), rel=1e-9)


async def test_sliced_raw_rows_equal_single_rows():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        start = base + timedelta(minutes=17)  # tepi kiri parsial
        end = base + timedelta(hours=48)
        async with SessionLocal() as db:
            single = await svc._series_rows_raw(
                db, "traffic", start, end, None, 60)
        async with SessionLocal() as db:
            sliced = await svc._run_series_path(
                db, "traffic", start, end, None, 60, None,
                lambda sdb, s, e: svc._series_rows_raw(
                    sdb, "traffic", s, e, None, 60))
        assert len(single) == 48
        _assert_rows_equal(single, sliced)
    finally:
        await _cleanup(admin, olt, onus)


async def test_sliced_rollup_rows_equal_single_with_position_duplicates():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        start = base
        end = base + timedelta(hours=48)
        async with SessionLocal() as db:
            await svc.recompute_rollup(db, start, end)
            await db.commit()
        # ONU pindah PON di tengah satu bucket: dua baris rollup
        # (bucket, ONU) berbeda posisi wajib digabung tingkat dalam
        # pada kedua bentuk, teriris maupun tunggal.
        dup_bucket = base + timedelta(hours=30)
        async with SessionLocal() as db:
            db.add(OnuGraphRollup(
                onu_id=onus[0].id, kind="traffic", hour_start=dup_bucket,
                slot=2, port=3, sum_a=3_000_000, n_a=2,
                sum_b=1_500_000, n_b=2))
            await db.commit()
        async with SessionLocal() as db:
            single = await svc._series_rows_rollup(
                db, "traffic", start, end, None, 30)
        async with SessionLocal() as db:
            sliced = await svc._run_series_path(
                db, "traffic", start, end, None, 30, None,
                lambda sdb, s, e: svc._series_rows_rollup(
                    sdb, "traffic", s, e, None, 30))
        _assert_rows_equal(single, sliced)
        # Bucket duplikat: ONU terukur tetap 2 (bukan 3 baris posisi)
        # dan rata-rata ONU pindah memakai jumlah gabungan.
        dup_row = next(r for r in sliced if r[0] == dup_bucket)
        assert dup_row[3] == 2
    finally:
        await _cleanup(admin, olt, onus)


async def test_sliced_series_rows_with_source_equal_single(monkeypatch):
    """Jalur utuh _series_rows_with_source: pengirisan aktif dan
    dimatikan memberi baris serta sumber yang sama."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        start = base
        end = base + timedelta(hours=48)
        async with SessionLocal() as db:
            await svc.recompute_rollup(db, start, end)
            await db.commit()
        async with SessionLocal() as db:
            sliced_rows, sliced_src = await svc._series_rows_with_source(
                db, "traffic", start, end, None, 60)
        monkeypatch.setattr(svc, "_series_slicing_ok",
                            lambda db, onu_ids, pon: False)
        async with SessionLocal() as db:
            single_rows, single_src = await svc._series_rows_with_source(
                db, "traffic", start, end, None, 60)
        assert sliced_src == single_src
        _assert_rows_equal(single_rows, sliced_rows)
    finally:
        await _cleanup(admin, olt, onus)


# --- Tiga bug 2026-12-02 tidak regresi pada jalur ini ---

def test_points_traffic_bps_stays_int_not_decimal_string():
    ts = datetime(2026, 12, 10, 0, 0, tzinfo=UTC)
    points = svc._points("traffic", [(ts, 1_500_000.4, 750_000.6, 2, 2)])
    assert points[0].download_bps == 1_500_000
    assert isinstance(points[0].download_bps, int)
    assert isinstance(points[0].upload_bps, int)


def test_slice_width_is_timedelta_aligned_to_epoch():
    # date_bin di tingkat dalam menerima timedelta(minutes=bucket_min);
    # tepi irisan memakai timedelta yang sama dari EPOCH yang sama,
    # bukan string interval atau grid jam dinding.
    end = datetime(2026, 12, 10, 5, 13, tzinfo=UTC)
    windows = svc._slice_windows(end - timedelta(hours=48), end, 60)
    assert windows is not None
    for edge, _ in windows[1:]:
        assert (edge - svc.EPOCH) % timedelta(minutes=60) == timedelta(0)
        assert edge.minute == 0 and edge.second == 0
