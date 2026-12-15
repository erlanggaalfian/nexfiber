"""Rollup per jam Graph Data: kesetaraan dengan agregasi mentah, jalur
cadangan saat rollup belum siap, dan konsistensi after hapus/purge.

DB nyata, skip bila Postgres mati (pola test_graph_data.py). Semua baris
bertanda tag acak dan dibersihkan sendiri.
"""

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, select, text

from app.core.db import SessionLocal, engine
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory, OnuTrafficHistory
from app.models.user import User
from app.schemas.graph_data import GraphDeleteRequest, GraphRetention
from app.services import graph_data_service as svc


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def _floor_hour(dt: datetime) -> datetime:
    return dt.replace(minute=0, second=0, microsecond=0)


async def _seed(tag: str):
    """Admin + OLT + 2 ONU + sampel 50 jam (traffic 30-minute time limit, signal 1 jam)."""
    base = _floor_hour(datetime.now(UTC) - timedelta(days=3))
    async with SessionLocal() as db:
        admin = User(username=f"gr_{tag}", full_name=tag, password_hash="x", role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"gr_{tag}", host="192.0.2.20", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=30000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in (1, 2):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"GR{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        await db.flush()
        for idx, onu in enumerate(onus):
            for step in range(100):  # 50 jam, tiap 30 menit
                at = base + timedelta(minutes=30 * step)
                in_bps = None if step == 20 else 1_000_000 + idx * 100_000 + step * 1_000
                db.add(OnuTrafficHistory(
                    onu_id=onu.id, in_octets=1, out_octets=2,
                    in_bps=in_bps, out_bps=(in_bps // 2 if in_bps else None),
                    sampled_at=at))
            for hour in range(50):
                at = base + timedelta(hours=hour)
                rx = 5.0 if hour == 5 else (-20.0 - idx)  # artefak >= 0 harus tersisih
                db.add(OnuSignalHistory(
                    onu_id=onu.id, status="online", rx_power_dbm=rx,
                    olt_rx_power_dbm=-23.0, sampled_at=at))
            db.add(OnuSignalHistory(  # baris status_change tanpa Rx: cakupan saja
                onu_id=onu.id, status="offline", rx_power_dbm=None,
                sampled_at=base + timedelta(hours=7, minutes=30)))
        await db.commit()
    return admin, olt, onus, base


async def _cleanup(admin, olt, onus):
    async with SessionLocal() as db:
        onu_ids = [o.id for o in onus]
        await db.execute(delete(ActivityLog).where(ActivityLog.user_id == admin.id))
        await db.execute(delete(OnuGraphRollup).where(OnuGraphRollup.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuTrafficHistory).where(OnuTrafficHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(OnuSignalHistory).where(OnuSignalHistory.onu_id.in_(onu_ids)))
        await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt.id))
        await db.execute(delete(Olt).where(Olt.id == olt.id))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


def _assert_rows_equal(raw_rows, rollup_rows):
    assert len(raw_rows) == len(rollup_rows)
    for raw, roll in zip(raw_rows, rollup_rows):
        assert raw[0] == roll[0]                      # bucket sama
        assert raw[3] == roll[3]                      # cakupan ONU sama
        for a, b in ((raw[1], roll[1]), (raw[2], roll[2])):
            if a is None:
                assert b is None
            else:
                assert float(a) == pytest.approx(float(b), rel=1e-9)


async def test_rollup_matches_raw_aggregation():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        start, end = base, base + timedelta(hours=50)
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await svc.recompute_rollup(db, start, end, onu_ids=onu_ids)
            await db.commit()
            for kind in ("traffic", "signal"):
                for bucket_min in (30, 60, 240, 720):
                    raw = await svc._series_rows_raw(db, kind, start, end, onu_ids, bucket_min)
                    roll = await svc._series_rows_rollup(db, kind, start, end, onu_ids, bucket_min)
                    _assert_rows_equal(raw, roll)
            # Rata-rata signal menyisihkan artefak rx=5.0: rata-rata dua ONU
            # (-20 dan -21) harus -20.5, bukan tertarik ke atas.
            rows = await svc._series_rows_rollup(db, "signal", start, end, onu_ids, 720)
            assert float(rows[0][1]) == pytest.approx(-20.5)
    finally:
        await _cleanup(admin, olt, onus)


async def test_rollup_ready_gate_and_series_fallback():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            end = datetime.now(UTC)
            start = end - timedelta(hours=168)
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            # Gate kesegaran bersifat global per jenis: jendela yang berakhir
            # jauh di masa depan tidak pernah dilayani rollup (hi rollup
            # tidak mungkin menjangkaunya), jadi _series_rows harus jatuh
            # kembali ke agregasi mentah dengan hasil yang sama persis.
            future_end = end + timedelta(days=3)
            assert not await svc._rollup_ready(db, "traffic", start, future_end)
            via_gate = await svc._series_rows(db, "traffic", start, future_end, onu_ids, 240)
            raw = await svc._series_rows_raw(db, "traffic", start, future_end, onu_ids, 240)
            _assert_rows_equal(raw, via_gate)
            # Sesudah refresh, jendela yang berakhir di ujung data seed
            # dilayani rollup dan hasilnya sama dengan hitungan mentah pada
            # bucket yang sama. Ujung jendela memakai akhir sampel seed
            # (base+50 jam), bukan "sekarang": rollup hanya punya baris pada
            # jam yang berisi sampel, jadi gate kesegaran terhadap waktu
            # sekarang bergantung pada data tes lain yang kebetulan segar.
            await svc.refresh_rollup(db)
            seed_end = base + timedelta(hours=50)
            assert await svc._rollup_ready(db, "traffic", start, seed_end)
            via_rollup = await svc._series_rows(db, "traffic", start, seed_end, onu_ids, 240)
            raw_now = await svc._series_rows_raw(db, "traffic", start, seed_end, onu_ids, 240)
            assert len(via_rollup) == len(raw_now)
            mid = len(raw_now) // 2
            assert float(via_rollup[mid][1]) == pytest.approx(float(raw_now[mid][1]))
            result = await svc.series(db, admin, "traffic", "1w", olt.id)
            assert result.points
    finally:
        await _cleanup(admin, olt, onus)


async def test_delete_range_recomputes_rollup():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, base = await _seed(tag)
    try:
        async with SessionLocal() as db:
            await svc.refresh_rollup(db)
            # Hapus hari tengah (tanggal WIB dari base+1 hari).
            middle = (base + timedelta(days=1)).astimezone(svc.WIB).date()
            body = GraphDeleteRequest(kinds=["traffic"], date_from=middle,
                                      date_to=middle, olt_id=olt.id, confirm=True)
            result = await svc.delete_range(db, body, admin)
            await db.commit()
            assert result.deleted["traffic"] > 0
            start, end = base, base + timedelta(hours=50)
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            raw = await svc._series_rows_raw(db, "traffic", start, end, onu_ids, 240)
            roll = await svc._series_rows_rollup(db, "traffic", start, end, onu_ids, 240)
            _assert_rows_equal(raw, roll)  # rollup tidak menampilkan yang terhapus
    finally:
        await _cleanup(admin, olt, onus)


async def test_purge_expired_trims_rollup_and_recomputes_straddle_hour(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, onus, _base = await _seed(tag)
    try:
        now = _floor_hour(datetime.now(UTC)) + timedelta(minutes=30)
        cutoff_hour = _floor_hour(now - timedelta(days=30))
        async with SessionLocal() as db:
            for onu in onus:
                db.add_all([
                    OnuTrafficHistory(onu_id=onu.id, in_octets=1, out_octets=2,
                                      in_bps=111, out_bps=55,
                                      sampled_at=cutoff_hour - timedelta(hours=2)),
                    OnuTrafficHistory(onu_id=onu.id, in_octets=1, out_octets=2,
                                      in_bps=222, out_bps=66,
                                      sampled_at=cutoff_hour + timedelta(minutes=5)),
                    OnuTrafficHistory(onu_id=onu.id, in_octets=1, out_octets=2,
                                      in_bps=333, out_bps=77,
                                      sampled_at=cutoff_hour + timedelta(minutes=50)),
                ])
            await db.commit()
            # Rollup untuk jam-jam uji dibuat eksplisit: refresh berkala
            # hanya menjangkau jendela sejak jam terakhir, bukan 30 hari lalu.
            await svc.recompute_rollup(
                db, cutoff_hour - timedelta(hours=3), cutoff_hour + timedelta(hours=2),
                onu_ids=select(Onu.id).where(Onu.id.in_([o.id for o in onus])),
                kinds=("traffic",))
            await db.commit()
            pre = await db.scalar(select(func.count(OnuGraphRollup.id)).where(
                OnuGraphRollup.onu_id.in_([o.id for o in onus]),
                OnuGraphRollup.kind == "traffic",
                OnuGraphRollup.hour_start < cutoff_hour))
            assert pre == 2  # satu jam lama per ONU, sebelum purge

            async def fake_retention(_db):
                return GraphRetention(traffic=30, signal=0)

            monkeypatch.setattr(svc, "get_retention", fake_retention)
            await svc.purge_expired(db, now=now)

            onu_ids = [o.id for o in onus]
            old_rollup = await db.scalar(select(func.count(OnuGraphRollup.id)).where(
                OnuGraphRollup.onu_id.in_(onu_ids), OnuGraphRollup.kind == "traffic",
                OnuGraphRollup.hour_start < cutoff_hour))
            assert old_rollup == 0
            # Bucket terpotong cutoff (cutoff = cutoff_hour+30mnt, bucket
            # 30 menit putaran 66): bucket [cutoff_hour, +30mnt) hanya
            # memuat sampel +5mnt yang sudah ter-purge, jadi tidak ada
            # baris rollup di sana; bucket [+30mnt, +60mnt) memuat sampel
            # +50mnt yang tersisa, n=1 sum=333 per ONU.
            gone = await db.scalar(select(func.count(OnuGraphRollup.id)).where(
                OnuGraphRollup.onu_id.in_(onu_ids), OnuGraphRollup.kind == "traffic",
                OnuGraphRollup.hour_start == cutoff_hour))
            assert gone == 0
            straddle = list(await db.execute(select(
                OnuGraphRollup.n_a, OnuGraphRollup.sum_a).where(
                OnuGraphRollup.onu_id.in_(onu_ids), OnuGraphRollup.kind == "traffic",
                OnuGraphRollup.hour_start == cutoff_hour + timedelta(minutes=30))))
            assert len(straddle) == 2
            for n_a, sum_a in straddle:
                assert n_a == 1
                assert float(sum_a) == 333
    finally:
        await _cleanup(admin, olt, onus)


async def test_rollup_schedule_runs_immediately_at_worker_start():
    """Jalan pertama rollup is not menunggu satu interval 15-minute time limit.

    Tanpa ini, backfill after deploy (tabel rollup kosong) dan
    penyembuhan celah after worker mati tertunda sampai 15-minute time limit,
    dan seri rentang panjang tetap memakai agregasi mentah selama itu.
    """
    from app.worker import schedules

    before = datetime.now(UTC)
    scheduler = schedules.start_scheduler()
    try:
        jobs = [j for j in scheduler.get_jobs()
                if j.func is schedules.refresh_graph_rollup]
        assert len(jobs) == 1
        assert jobs[0].trigger.interval.total_seconds() == 900
        assert jobs[0].next_run_time is not None
        assert before <= jobs[0].next_run_time <= before + timedelta(seconds=60)
    finally:
        scheduler.shutdown(wait=False)
