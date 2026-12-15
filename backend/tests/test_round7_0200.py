"""Audit area E (kinerja) putaran ketujuh, jalan 2026-12-04 02:00 WIB.

Menuntaskan pekerjaan jalan 01:00 yang terputus sebelum commit:
indeks histori INCLUDE kolom Value (migrasi e2130a000003), query
histori/sampler yang only menarik kolom yang dibaca, load_only pada
daftar log dan OLT supaya JSONB/kredensial is not ikut tertarik, dan
count() menggantikan count(id) on bucket signal.

Tes memastikan perilaku is not berubah: Value SignalPoint sama,
sample_count bucket sama, sampel terakhir sampler benar, dan entitas
hasil load_only cannot hold kolom berat di __dict__.
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.rbac import scope_olt_ids
from app.core.security import hash_password
from app.models.activity_log import ActivityLog
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory, OnuTrafficHistory
from app.models.user import User
from app.repositories import activity_log_repo, olt_repo, onu_repo
from app.services import onu_service
from app.services.onu_traffic_history_service import _previous


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


def test_index_include_histori_selaras_migrasi():
    sig = {ix.name: ix for ix in OnuSignalHistory.__table__.indexes}
    v2 = sig["ix_onu_signal_onu_sampled_v2"]
    assert [c.name for c in v2.columns] == ["onu_id", "sampled_at"]
    assert set(v2.dialect_options["postgresql"]["include"]) == {
        "rx_power_dbm", "tx_power_dbm", "olt_rx_power_dbm", "status",
        "source"}
    fleet = sig["ix_onu_signal_sampled_onu_v2"]
    assert set(fleet.dialect_options["postgresql"]["include"]) == {
        "rx_power_dbm", "olt_rx_power_dbm", "source"}
    assert "ix_onu_signal_onu_sampled" not in sig
    traf = {ix.name: ix for ix in OnuTrafficHistory.__table__.indexes}
    tv2 = traf["ix_onu_traffic_onu_sampled_v2"]
    # slot/port ikut INCLUDE sejak putaran 109: seri per PON membaca
    # cap posisi sampel dari indeks yang sama. octet + identitas
    # serial-posisi ikut sejak putaran 210: probe sampel sebelumnya
    # sampler membaca kolom itu dari indeks yang sama.
    assert set(tv2.dialect_options["postgresql"]["include"]) == {
        "in_bps", "out_bps", "slot", "port", "in_octets", "out_octets",
        "serial_number", "onu_index"}
    assert "ix_onu_traffic_onu_sampled" not in traf


async def _seed(tag: str):
    async with SessionLocal() as db:
        admin = User(username=f"r0200_{tag}", full_name=tag,
                     password_hash=hash_password("password1234"),
                     role="superadmin")
        db.add(admin)
        await db.flush()
        olt = Olt(name=f"r0200_{tag}", host="192.0.2.62", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=admin.id,
                  pon_port_count=16,
                  cli_port=31000 + int(tag, 16) % 15000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                  serial_number=f"R0200{tag}1", customer_name="Customer",
                  status="online", config_state="success",
                  rx_power_dbm=-21.0)
        db.add(onu)
        await db.commit()
        return SimpleNamespace(admin_id=admin.id, olt_id=olt.id,
                               onu_id=onu.id, serial=onu.serial_number)


async def _cleanup(tag: str, ids) -> None:
    async with SessionLocal() as db:
        await db.execute(delete(OnuSignalHistory).where(
            OnuSignalHistory.onu_id == ids.onu_id))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id == ids.onu_id))
        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id == ids.olt_id))
        await db.execute(delete(Onu).where(Onu.id == ids.onu_id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == ids.olt_id))
        await db.execute(delete(Olt).where(Olt.id == ids.olt_id))
        await db.execute(delete(User).where(User.id == ids.admin_id))
        await db.commit()


async def test_signal_history_24h_dan_bucket_tidak_berubah():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            db.add_all([
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-20.0,
                                 tx_power_dbm=2.0, olt_rx_power_dbm=-24.0,
                                 status="online",
                                 sampled_at=now - timedelta(minutes=50)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-30.0,
                                 status="los", source="status_change",
                                 sampled_at=now - timedelta(minutes=40)),
                OnuSignalHistory(onu_id=ids.onu_id, rx_power_dbm=-22.0,
                                 tx_power_dbm=2.5, olt_rx_power_dbm=-26.0,
                                 status="online",
                                 sampled_at=now - timedelta(minutes=10)),
            ])
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            raw = await onu_service.signal_history(db, ids.serial, "24h", admin)
            assert [p.rx_power_dbm for p in raw] == [-20.0, -30.0, -22.0]
            assert all(isinstance(p.rx_power_dbm, float) for p in raw)
            assert raw[1].source == "status_change"
            # Jalur bucket SQL (count()) harus sama dengan rujukan Python
            # yang kini membaca baris kolom-terbatas dari repo.
            week = await onu_service.signal_history(db, ids.serial, "7d", admin)
            rows = await onu_repo.signal_history(
                db, ids.onu_id, now - timedelta(days=7))
            py = onu_service.aggregate_signal_points(
                rows, onu_service.SIGNAL_BUCKETS["7d"])
            assert len(week) == len(py)
            for a, b in zip(week, py):
                assert a.sampled_at == b.sampled_at
                assert a.rx_power_dbm == b.rx_power_dbm
                assert a.status == b.status
                assert a.sample_count == b.sample_count
            assert sum(p.sample_count for p in week) == 3
    finally:
        await _cleanup(tag, ids)


async def test_previous_sampler_mengambil_sampel_terbaru():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        now = datetime.now(UTC)
        async with SessionLocal() as db:
            db.add_all([
                OnuTrafficHistory(onu_id=ids.onu_id, in_octets=100,
                                  out_octets=200, in_bps=1.0, out_bps=2.0,
                                  sampled_at=now - timedelta(minutes=10)),
                OnuTrafficHistory(onu_id=ids.onu_id, in_octets=300,
                                  out_octets=500, in_bps=3.0, out_bps=4.0,
                                  sampled_at=now - timedelta(minutes=5)),
            ])
            await db.commit()
        async with SessionLocal() as db:
            # Putaran 72: _previous dibatasi jendela since (max_delta
            # sampler); sampel 5 dan 10 menit lalu masuk jendela 15
            # menit, sampel lebih tua dari jendela tidak terbaca.
            prev = await _previous(
                db, [ids.onu_id], since=now - timedelta(minutes=15))
            assert prev[ids.onu_id].in_octets == 300
            assert prev[ids.onu_id].out_octets == 500
            assert await _previous(db, [], since=now) == {}
            assert await _previous(
                db, [ids.onu_id],
                since=now - timedelta(minutes=1)) == {}
    finally:
        await _cleanup(tag, ids)


async def test_load_only_log_dan_olt_tidak_menarik_kolom_berat():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    ids = await _seed(tag)
    try:
        async with SessionLocal() as db:
            db.add(ActivityLog(
                created_at=datetime.now(UTC),
                user_id=ids.admin_id, olt_id=ids.olt_id, onu_id=ids.onu_id,
                action="onu.reboot", entity_type="onu",
                entity_id=str(ids.onu_id), success=True,
                before={"besar": "x" * 500}, after={"besar": "y" * 500},
                raw_command="reboot", raw_output="ok"))
            await db.commit()
        async with SessionLocal() as db:
            admin = await db.get(User, ids.admin_id)
            rows, total = await activity_log_repo.search(
                db, scope_olt_ids(admin), q=None, olt_id=ids.olt_id,
                user_id=None, actions=None, category=None, since=None,
                until=None, page=1, size=10, viewer_id=ids.admin_id)
            assert total == 1
            log = rows[0][0]
            assert "before" not in log.__dict__
            assert "after" not in log.__dict__
            assert log.action == "onu.reboot"
            # Putaran 39 (E-06): daftar log tidak lagi memuat raw utuh
            # pada entitas; kepala raw datang sebagai kolom substr
            # (baris[4]=raw_command, baris[5]=raw_output, baris[6]=has_raw).
            assert "raw_output" not in log.__dict__
            assert rows[0][4] == "reboot" and rows[0][5] == "ok"
            assert rows[0][6] is True
            olt_rows = await olt_repo.list_rows(db, scope_olt_ids(admin))
            mine = [r for r in olt_rows if r[0].id == ids.olt_id]
            assert len(mine) == 1
            olt = mine[0][0]
            assert "cli_password_enc" not in olt.__dict__
            assert "snmp_community_enc" not in olt.__dict__
            assert "cards" not in olt.__dict__
            assert olt.name == f"r0200_{tag}" and str(olt.host) == "192.0.2.62"
    finally:
        await _cleanup(tag, ids)
