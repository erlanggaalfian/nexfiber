"""Audit lapisan data putaran 5 (2026-12-03 20:00 WIB).

Yang dijaga:
- Penyebut armada seri Graph Data: ONU down tanpa baris histori tetap
  terhitung di onu_total, dan lantai _covered_buckets adalah separuh
  armada aktif, not separuh puncak seri.
- Rata-rata seri adalah rata-rata dari rata-rata per ONU, dan baris
  source='status_change' (salinan Rx lama) is not ikut dirata-rata,
  baik di jalur mentah, rollup, maupun histori per ONU.
- Titik pertama seri rollup is not mendahului awal rentang.
- Pending belongs to OLT nonaktif dan pending serial terdaftar failed tidak
  ditawarkan; angka dashboard sama dengan isi halaman Unconfigured.
- Cache tipe katalog per siklus di sync_onu_metadata_snmp.
- Purge log aktivitas membawa predikat created_at di DELETE luar
  (partition pruning).

DB nyata, skip bila Postgres mati (pola test_graph_rollup.py).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, event, select, text

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.drivers.types import OnuMetadataSample
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuGraphRollup, OnuSignalHistory, OnuTrafficHistory
from app.models.onu_type import OnuType
from app.models.unconfigured_onu import UnconfiguredOnu
from app.models.user import User
from app.repositories import onu_repo
from app.services import (
    dashboard_service,
    housekeeping_service,
    master_data_service,
    onu_service,
    sync_service,
)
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


# ---------------------------------------------------------------- unit

def test_covered_buckets_floor_is_half_the_fleet():
    ts = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    # Total per bucket menyusut mengikuti yang down; lantai armada
    # (10/2 = 5) tetap membuang bucket berukuran 4 walau total bucket
    # itu sendiri 4 (lantai puncak lama akan mempertahankannya).
    rows = [(ts, -21.0, -25.0, 10, 10), (ts, -20.0, -24.0, 4, 4),
            (ts, -21.5, -25.0, 6, 6)]
    covered = svc._covered_buckets(rows, fleet_total=10)
    assert [r[3] for r in covered] == [10, 6]


def test_points_use_fleet_denominator():
    ts = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)
    points = svc._points("signal", [(ts, -21.0, -25.0, 2, 2)], fleet_total=3)
    assert points[0].onu_measured == 2
    assert points[0].onu_total == 3


def test_aggregate_signal_points_excludes_status_change_copy():
    base = datetime(2026, 12, 3, 10, 0, tzinfo=UTC)

    def row(minutes, rx, olt_rx, status, source):
        return SimpleNamespace(
            sampled_at=base + timedelta(minutes=minutes),
            rx_power_dbm=rx, tx_power_dbm=None, olt_rx_power_dbm=olt_rx,
            status=status, source=source)

    points = onu_service.aggregate_signal_points([
        row(1, -20.0, -25.0, "online", "optical"),
        # Salinan Rx terakhir sebelum LOS: bukan pengukuran baru.
        row(2, -30.0, -31.0, "los", "status_change"),
    ], timedelta(minutes=30))
    assert len(points) == 1
    assert points[0].rx_power_dbm == -20.0
    assert points[0].olt_rx_power_dbm == -25.0
    # Status terburuk dan sample_count tetap memakai baris salinan.
    assert points[0].status == "los"
    assert points[0].sample_count == 2


# ---------------------------------------------------------------- DB seed

async def _seed(tag: str, onu_count: int = 3, inactive_olt: bool = False):
    async with SessionLocal() as db:
        admin = User(username=f"r5_{tag}", full_name=tag, password_hash="x",
                     role="admin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r5_{tag}", host="192.0.2.60", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=admin.id, pon_port_count=16,
                  cli_port=26000 + int(tag, 16) % 20000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onus = []
        for idx in range(1, onu_count + 1):
            onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=idx,
                      serial_number=f"R5{tag}{idx}", status="online")
            db.add(onu)
            onus.append(onu)
        olt_inactive = pon_inactive = None
        if inactive_olt:
            olt_inactive = Olt(
                name=f"r5_{tag}_off", host="192.0.2.61", vendor="zte",
                model="C320", cli_username="x", cli_password_enc=b"x",
                snmp_community_enc=b"x", owner_id=admin.id, pon_port_count=16,
                cli_port=27000 + int(tag, 16) % 20000, is_active=False)
            db.add(olt_inactive)
            await db.flush()
            pon_inactive = PonPort(olt_id=olt_inactive.id, slot=1, port=1)
            db.add(pon_inactive)
            await db.flush()
        await db.commit()
    return admin, olt, pon, onus, olt_inactive, pon_inactive


async def _cleanup(tag, admin, olts, pons):
    async with SessionLocal() as db:
        olt_ids = [o.id for o in olts if o is not None]
        onu_ids = list((await db.execute(
            select(Onu.id).where(Onu.olt_id.in_(olt_ids)))).scalars().all())
        await db.execute(delete(ActivityLog).where(
            ActivityLog.user_id == admin.id))
        if onu_ids:
            await db.execute(delete(OnuGraphRollup).where(
                OnuGraphRollup.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuTrafficHistory).where(
                OnuTrafficHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(OnuSignalHistory).where(
                OnuSignalHistory.onu_id.in_(onu_ids)))
            await db.execute(delete(Onu).where(Onu.id.in_(onu_ids)))
        await db.execute(delete(UnconfiguredOnu).where(
            UnconfiguredOnu.olt_id.in_(olt_ids)))
        await db.execute(delete(PonPort).where(
            PonPort.id.in_([p.id for p in pons if p is not None])))
        await db.execute(delete(Olt).where(Olt.id.in_(olt_ids)))
        await db.execute(delete(OnuType).where(
            OnuType.name.ilike(f"%{tag}%")))
        await db.execute(delete(User).where(User.id == admin.id))
        await db.commit()


# ---------------------------------------------------------------- grafik

async def test_signal_series_fleet_denominator_counts_down_onu():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, onus, _oi, _pi = await _seed(tag, onu_count=3)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            # Baris ONU ada sebelum sampelnya (seperti produksi: sampel
            # tidak pernah mendahului barisnya); armada per bucket
            # dihitung dari created_at, jadi fixture menua barisnya.
            for seeded in onus:
                row = await db.get(Onu, seeded.id)
                row.created_at = now - timedelta(days=1)
            # ONU ketiga down sepanjang rentang: tidak ada baris histori.
            down = await db.get(Onu, onus[2].id)
            down.status = "offline"
            for onu, rx in ((onus[0], -20.0), (onus[1], -22.0)):
                for minutes in (40, 10):
                    db.add(OnuSignalHistory(
                        onu_id=onu.id, status="online", rx_power_dbm=rx,
                        olt_rx_power_dbm=-25.0, source="optical",
                        sampled_at=now - timedelta(minutes=minutes)))
            await db.commit()
        async with SessionLocal() as db:
            result = await svc.series(db, admin, "signal", "1d", olt.id)
        assert result.points
        for point in result.points:
            assert point.onu_measured == 2
            assert point.onu_total == 3
            assert point.rx_dbm == pytest.approx(-21.0)
    finally:
        await _cleanup(tag, admin, [olt], [pon])


async def test_series_per_onu_average_and_status_change_excluded():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, onus, _oi, _pi = await _seed(tag, onu_count=2)
    try:
        base = _floor_hour(datetime.now(UTC) - timedelta(days=2))
        async with SessionLocal() as db:
            # ONU 1: satu sampel. ONU 2: tiga sampel. Rata-rata per ONU
            # signal = (-20 + -26)/2 = -23; tertimbang sampel = -24,5.
            db.add(OnuSignalHistory(
                onu_id=onus[0].id, status="online", rx_power_dbm=-20.0,
                olt_rx_power_dbm=-24.0, source="optical",
                sampled_at=base + timedelta(minutes=5)))
            for minutes in (5, 15, 25):
                db.add(OnuSignalHistory(
                    onu_id=onus[1].id, status="online", rx_power_dbm=-26.0,
                    olt_rx_power_dbm=-28.0, source="optical",
                    sampled_at=base + timedelta(minutes=minutes)))
            # Salinan status_change ONU 2: Rx -38 sah secara rentang,
            # tetapi bukan pengukuran dan tidak boleh menarik rata-rata.
            db.add(OnuSignalHistory(
                onu_id=onus[1].id, status="offline", rx_power_dbm=-38.0,
                olt_rx_power_dbm=-39.0, source="status_change",
                sampled_at=base + timedelta(minutes=10)))
            # Traffic: per ONU (1000 + 3000)/2 = 2000; tertimbang 2500.
            db.add(OnuTrafficHistory(
                onu_id=onus[0].id, in_octets=1, out_octets=1,
                in_bps=1000, out_bps=500,
                sampled_at=base + timedelta(minutes=5)))
            for minutes in (5, 15, 25):
                db.add(OnuTrafficHistory(
                    onu_id=onus[1].id, in_octets=1, out_octets=1,
                    in_bps=3000, out_bps=1500,
                    sampled_at=base + timedelta(minutes=minutes)))
            await db.commit()
        start, end = base, base + timedelta(hours=2)
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await svc.recompute_rollup(db, start, end, onu_ids=onu_ids)
            await db.commit()
            for rows in (
                await svc._series_rows_raw(db, "signal", start, end, onu_ids, 60),
                await svc._series_rows_rollup(db, "signal", start, end, onu_ids, 60),
            ):
                assert len(rows) == 1
                assert float(rows[0][1]) == pytest.approx(-23.0)
                assert float(rows[0][2]) == pytest.approx(-26.0)
                assert rows[0][3] == 2
            for rows in (
                await svc._series_rows_raw(db, "traffic", start, end, onu_ids, 60),
                await svc._series_rows_rollup(db, "traffic", start, end, onu_ids, 60),
            ):
                assert len(rows) == 1
                assert float(rows[0][1]) == pytest.approx(2000.0)
                assert float(rows[0][2]) == pytest.approx(1000.0)
    finally:
        await _cleanup(tag, admin, [olt], [pon])


async def test_first_bucket_label_not_before_range_start():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, onus, _oi, _pi = await _seed(tag, onu_count=2)
    try:
        # Batas bucket 12 jam selaras epoch; start 90 menit sesudahnya
        # membuat label bucket pertama (batas itu) mendahului start.
        day = _floor_hour(datetime.now(UTC) - timedelta(days=3))
        boundary = day.replace(hour=(day.hour // 12) * 12)
        start = boundary + timedelta(minutes=90)
        async with SessionLocal() as db:
            for onu in onus:
                for hour in range(2, 11):
                    db.add(OnuTrafficHistory(
                        onu_id=onu.id, in_octets=1, out_octets=1,
                        in_bps=1000, out_bps=500,
                        sampled_at=boundary + timedelta(hours=hour)))
            await db.commit()
        end = boundary + timedelta(hours=12)
        async with SessionLocal() as db:
            onu_ids = await svc._onu_ids(db, admin, olt.id)
            await svc.recompute_rollup(db, boundary, end, onu_ids=onu_ids,
                                       kinds=("traffic",))
            await db.commit()
            roll = await svc._series_rows_rollup(
                db, "traffic", start, end, onu_ids, 720)
            raw = await svc._series_rows_raw(
                db, "traffic", start, end, onu_ids, 720)
        assert roll and roll[0][0] == start
        assert raw and raw[0][0] == start
    finally:
        await _cleanup(tag, admin, [olt], [pon])


# ---------------------------------------------------------------- pending

async def test_pending_hidden_for_inactive_olt_and_failed_registration():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, onus, olt_off, pon_off = await _seed(
        tag, onu_count=1, inactive_olt=True)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            failed = await db.get(Onu, onus[0].id)
            failed.config_state = "failed"
            db.add_all([
                # Pending baru di OLT aktif: satu-satunya yang tampil.
                UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                                serial_number=f"R5{tag}NEW",
                                first_seen_at=now, last_seen_at=now),
                # Serial sama dengan baris failed: tidak ditawarkan.
                UnconfiguredOnu(olt_id=olt.id, pon_port_id=pon.id,
                                serial_number=failed.serial_number,
                                first_seen_at=now, last_seen_at=now),
                # Pending OLT nonaktif: tidak ditawarkan.
                UnconfiguredOnu(olt_id=olt_off.id, pon_port_id=pon_off.id,
                                serial_number=f"R5{tag}OFF",
                                first_seen_at=now, last_seen_at=now),
            ])
            await db.commit()
        async with SessionLocal() as db:
            full_scope = scope_olt_ids(admin)
            rows, total = await onu_repo.list_pending_with_total(
                db, None, full_scope, limit=1000)
            page_count = await onu_repo.count_pending_filtered(
                db, None, full_scope)
            assert total == page_count
            dashboard_count = await onu_repo.count_pending(
                db, dashboard_service._active_scope(admin))
        assert {r[0].serial_number for r in rows} == {f"R5{tag}NEW"}
        assert page_count == len(rows) == 1
        assert dashboard_count == page_count
    finally:
        await _cleanup(tag, admin, [olt, olt_off], [pon, pon_off])


# ---------------------------------------------------------------- metadata

class _MetadataDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_onu_metadata(self):
        return self.samples


async def test_metadata_snmp_type_cache_per_cycle(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, onus, _oi, _pi = await _seed(tag, onu_count=2)
    try:
        type_name = f"R5TYPE{tag}"
        samples = [
            OnuMetadataSample(slot=1, port=1, onu_id=idx, name="",
                              description="", onu_type=type_name,
                              serial_number=onu.serial_number)
            for idx, onu in enumerate(onus, start=1)
        ]
        calls: list[str] = []
        original = master_data_service.get_or_create_onu_type

        async def counting(db, name):
            calls.append(name)
            return await original(db, name)

        monkeypatch.setattr(master_data_service, "get_or_create_onu_type",
                            counting)
        async with SessionLocal() as db:
            olt_row = await db.get(Olt, olt.id)
            out = await sync_service.sync_onu_metadata_snmp(
                db, olt_row, _MetadataDriver(samples))
            await db.commit()
        assert out["types_adopted"] == 2
        assert calls == [type_name]  # satu query katalog untuk dua ONU
        async with SessionLocal() as db:
            type_ids = list((await db.execute(select(Onu.onu_type_id).where(
                Onu.id.in_([o.id for o in onus])))).scalars().all())
        assert type_ids[0] is not None and type_ids[0] == type_ids[1]
    finally:
        await _cleanup(tag, admin, [olt], [pon])


# ---------------------------------------------------------------- purge

async def test_purge_activity_logs_outer_delete_carries_cutoff():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    admin, olt, pon, _onus, _oi, _pi = await _seed(tag, onu_count=1)
    log_ids: list[int] = []
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            old = ActivityLog(created_at=now - timedelta(days=400),
                              action=f"r5.{tag}.old", entity_type="test",
                              success=True, user_id=admin.id, olt_id=olt.id)
            recent = ActivityLog(created_at=now - timedelta(days=10),
                                 action=f"r5.{tag}.recent", entity_type="test",
                                 success=True, user_id=admin.id, olt_id=olt.id)
            db.add_all([old, recent])
            await db.commit()
            log_ids = [old.id, recent.id]
        statements: list[str] = []

        def _capture(conn, cursor, statement, parameters, context, executemany):
            statements.append(statement)

        event.listen(engine.sync_engine, "before_cursor_execute", _capture)
        try:
            async with SessionLocal() as db:
                removed = await housekeeping_service.purge_activity_logs(db, now)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", _capture)
        assert removed >= 1
        async with SessionLocal() as db:
            remaining = list((await db.execute(select(ActivityLog.id).where(
                ActivityLog.id.in_(log_ids)))).scalars().all())
        assert remaining == [log_ids[1]]
        deletes = [s for s in statements
                   if s.lstrip().upper().startswith("DELETE")
                   and "activity_logs" in s]
        # DELETE batch berkursor (B325-2): id dipilih SELECT berkursor
        # keyset, lalu DELETE luar tetap membawa predikat created_at
        # (pengaktif pruning) di samping daftar id batch.
        assert any("created_at" in s and " IN (" in s for s in deletes), deletes
    finally:
        await _cleanup(tag, admin, [olt], [pon])
