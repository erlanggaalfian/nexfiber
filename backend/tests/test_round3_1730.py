"""Putaran 1730 (rotasi backend c+d putaran ketiga):

- delta sampler mengikuti interval terkonfigurasi + batas laju fisik.
- _build_commands: field hilang menjadi ValidationError jelas, not KeyError.
- delete_olt menolak selagi job running.
- worker memvalidasi ulang cakupan pembuat job.
- transfer pemilik OLT memindahkan/menggandakan zone dan preset.
- agregat dashboard only OLT aktif.
- cakupan bucket grafik menghitung ONU terukur, not baris.

Tes DB nyata skip bila Postgres mati (pola test_dashboard_sql).
"""

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.core.exceptions import ConflictError, ValidationAppError
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuTrafficHistory
from app.models.onu_preset import OnuPreset
from app.models.onu_type import OnuType
from app.models.user import User
from app.models.zone import Zone
from app.services import dashboard_service, graph_data_service, olt_service
from app.services.onu_action_service import _build_commands
from app.services.onu_traffic_history_service import (
    MAX_PLAUSIBLE_BPS,
    delta_bps,
    max_delta_s_for,
)
from app.services.onu_traffic_service import _bps


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


# --- sampler: interval terkonfigurasi + batas fisik (murni) ---

def test_interval_30_menit_tidak_membuat_bps_none_permanen():
    """Interval 30-minute time limit: jeda satu siklus 1800 dtk must be menghasilkan laju.

    Dengan batas terpaku lama 1200 dtk, jeda ini selalu None."""
    assert max_delta_s_for(30) == 30 * 60 * 4
    assert delta_bps(0, 30_000_000, 1800.0, 64,
                     max_delta_s=max_delta_s_for(30)) == 30_000_000 * 8 // 1800
    # Empat siklus terlewat tetap None (worker mati lama).
    assert delta_bps(0, 30_000_000, max_delta_s_for(30) + 1, 64,
                     max_delta_s=max_delta_s_for(30)) is None


def test_lompatan_counter_di_atas_laju_fisik_none():
    """Counter 64-bit melompat maju jauh: lolos uji setengah-modulus,
    tetapi lajunya mustahil for satu ONU -> None, not lonjakan."""
    jump = (MAX_PLAUSIBLE_BPS // 8 + 1) * 300  # >10 Gbps selama 300 dtk
    assert delta_bps(0, jump, 300.0, 64) is None
    assert _bps(0, jump // 150, 64, 2.0) is None
    # Laju wajar 1 Gbps tetap terbaca.
    assert delta_bps(0, 37_500_000, 300.0, 64) == 1_000_000


# --- _build_commands: field hilang jelas (murni) ---

def _onu_pon():
    return (SimpleNamespace(onu_index=3, onu_type="ALL-ONT",
                            serial_number="ZTEG12345678"),
            SimpleNamespace(slot=1, port=2))


def test_build_move_tanpa_board_port_validation_error():
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError):
        _build_commands("move", onu, pon, {})
    with pytest.raises(ValidationAppError):
        _build_commands("move", onu, pon, {"board": "1", "port": 2})


def test_build_onu_type_tanpa_nama_validation_error():
    onu, pon = _onu_pon()
    with pytest.raises(ValidationAppError):
        _build_commands("onu-type", onu, pon, {})


def test_build_move_valid_menghasilkan_perintah():
    onu, pon = _onu_pon()
    cmds = _build_commands("move", onu, pon, {"board": 1, "port": 4})
    assert cmds and any("ZTEG12345678" in c for c in cmds)


# --- DB helpers ---

async def _seed_olt(tag: str, *, active=True, owner=None):
    async with SessionLocal() as db:
        if owner is None:
            owner = User(username=f"r3_{tag}", full_name=tag,
                         password_hash="x", role="admin")
            db.add(owner)
            await db.flush()
        olt = Olt(name=f"r3_{tag}", host="192.0.2.30", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=owner.id,
                  pon_port_count=16, is_active=active,
                  cli_port=41000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        pon = PonPort(olt_id=olt.id, slot=1, port=1)
        db.add(pon)
        await db.flush()
        await db.commit()
        return owner, olt, pon


async def _cleanup(tag: str):
    async with SessionLocal() as db:
        olt_ids = (await db.execute(
            select(Olt.id).where(Olt.name.like(f"%{tag}%")))).scalars().all()
        # Matikan OLT uji lebih dulu: worker terjadwal mengantre job untuk
        # OLT aktif, dan job yang masuk di tengah cleanup membuat hapus
        # OLT gagal FK lalu menyisakan seluruh seed (polusi 2026-12-03).
        from sqlalchemy import update as _update

        await db.execute(_update(Olt).where(Olt.id.in_(olt_ids or [0]))
                         .values(is_active=False))
        await db.commit()
        onu_ids = (await db.execute(
            select(Onu.id).where(Onu.olt_id.in_(olt_ids or [0])))).scalars().all()
        user_ids = (await db.execute(select(User.id).where(
            User.username.like(f"%{tag}%")))).scalars().all()
        from app.models.activity_log import ActivityLog

        await db.execute(delete(ActivityLog).where(
            ActivityLog.olt_id.in_(olt_ids or [0])
            | ActivityLog.onu_id.in_(onu_ids or [0])
            | ActivityLog.user_id.in_(user_ids or [0])))
        await db.execute(delete(OnuTrafficHistory).where(
            OnuTrafficHistory.onu_id.in_(onu_ids or [0])))
        await db.execute(delete(Job).where(
            Job.olt_id.in_(olt_ids or [0])
            | Job.onu_id.in_(onu_ids or [0])
            | Job.created_by.in_(user_ids or [0])))
        await db.execute(delete(Onu).where(Onu.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(PonPort).where(PonPort.olt_id.in_(olt_ids or [0])))
        await db.execute(delete(Olt).where(Olt.id.in_(olt_ids or [0])))
        user_ids = (await db.execute(select(User.id).where(
            User.username.like(f"%{tag}%")))).scalars().all()
        await db.execute(delete(OnuPreset).where(
            OnuPreset.owner_id.in_(user_ids or [0])))
        await db.execute(delete(Zone).where(Zone.owner_id.in_(user_ids or [0])))
        await db.execute(delete(OnuType).where(OnuType.name.like(f"%{tag}%")))
        await db.execute(delete(User).where(User.id.in_(user_ids or [0])))
        await db.commit()


async def test_delete_olt_membatalkan_job_baca_running():
    """Job baca running (sinkron berkala) is not lagi mengunci hapus:
    job dibatalkan dan OLT terhapus (kasus TGR 2026-12-05: sinkron
    tiap-minute time limit membuat jendela hapus is not pernah ada)."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt, _pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            job = Job(job_type="sync_olt_metrics", status="running",
                      olt_id=olt.id, payload={}, run_after=datetime.now(UTC))
            db.add(job)
            await db.commit()
            job_id = job.id
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            await olt_service.delete_olt(db, olt.id, user, olt.name)
        async with SessionLocal() as db:
            fresh = await db.get(Olt, olt.id)
            assert fresh.deleted_at is not None
            cancelled = await db.get(Job, job_id)
            assert cancelled.status == "cancelled"
            assert cancelled.locked_at is None
    finally:
        await _cleanup(tag)


async def test_delete_olt_ditolak_selagi_job_tulis_running():
    """Job tulis ke device yang running tetap mengunci hapus:
    perintah CLI-nya is not boleh terkirim after operator menghapus."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt, _pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            db.add(Job(job_type="authorize_onu", status="running",
                       olt_id=olt.id, payload={}, run_after=datetime.now(UTC)))
            await db.commit()
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            with pytest.raises(ConflictError, match="device write job"):
                await olt_service.delete_olt(db, olt.id, user, olt.name)
        async with SessionLocal() as db:
            fresh = await db.get(Olt, olt.id)
            assert fresh.deleted_at is None
    finally:
        await _cleanup(tag)


async def test_worker_membatalkan_job_pembuat_nonaktif():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt, _pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            creator = User(username=f"r3c_{tag}", full_name=tag,
                           password_hash="x", role="user",
                           admin_id=owner.id, is_active=False)
            db.add(creator)
            await db.flush()
            job = Job(job_type="sync_olt_metrics", status="running",
                      olt_id=olt.id, payload={}, created_by=creator.id,
                      run_after=datetime.now(UTC))
            db.add(job)
            await db.commit()
            job_id = job.id
        from app.worker.main import run_job

        await run_job(job_id, olt.id)
        async with SessionLocal() as db:
            fresh = await db.get(Job, job_id)
            assert fresh.status == "cancelled"
            assert "no longer authorized" in (fresh.error_message or "")
    finally:
        await _cleanup(tag)


async def test_transfer_pemilik_memindahkan_zona_dan_preset():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt, pon = await _seed_olt(tag)
        async with SessionLocal() as db:
            new_owner = User(username=f"r3n_{tag}", full_name=tag,
                             password_hash="x", role="admin")
            db.add(new_owner)
            await db.flush()
            otype = OnuType(name=f"r3t_{tag}")
            db.add(otype)
            await db.flush()
            zone = Zone(owner_id=owner.id, name=f"Zone {tag}")
            db.add(zone)
            await db.flush()
            preset = OnuPreset(owner_id=owner.id, name=f"Preset {tag}",
                               onu_type_id=otype.id, zone_id=zone.id)
            db.add(preset)
            await db.flush()
            db.add(Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                       serial_number=f"R3{tag}1", zone_id=zone.id,
                       preset_id=preset.id))
            await db.commit()
            new_owner_id, zone_id, preset_id = new_owner.id, zone.id, preset.id
        async with SessionLocal() as db:
            from app.schemas.olt import OltUpdate

            # Menentukan owner_id hanya boleh Superadmin (_owner_id).
            root = User(username=f"r3s_{tag}", full_name=tag,
                        password_hash="x", role="superadmin")
            db.add(root)
            await db.commit()
            await olt_service.update_olt(
                db, olt.id, OltUpdate(owner_id=new_owner_id), root)
        async with SessionLocal() as db:
            assert (await db.get(Zone, zone_id)).owner_id == new_owner_id
            assert (await db.get(OnuPreset, preset_id)).owner_id == new_owner_id
            assert (await db.get(Olt, olt.id)).owner_id == new_owner_id
    finally:
        await _cleanup(tag)


async def test_dashboard_mengabaikan_onu_olt_nonaktif():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt_off, pon_off = await _seed_olt(tag, active=False)
        _o2, olt_on, pon_on = await _seed_olt(tag + "b", owner=owner)
        async with SessionLocal() as db:
            db.add(Onu(olt_id=olt_off.id, pon_port_id=pon_off.id, onu_index=1,
                       serial_number=f"R3{tag}OFF", status="online"))
            db.add(Onu(olt_id=olt_on.id, pon_port_id=pon_on.id, onu_index=1,
                       serial_number=f"R3{tag}ON", status="online"))
            await db.commit()
        async with SessionLocal() as db:
            user = await db.get(User, owner.id)
            summary = await dashboard_service.summary(db, user)
            assert summary["onu_by_status"].get("online", 0) == 1
    finally:
        await _cleanup(tag)


async def test_cakupan_bucket_menghitung_yang_terukur():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:6]
    try:
        owner, olt, pon = await _seed_olt(tag)
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        bucket_a = now - timedelta(hours=2)
        bucket_b = now - timedelta(hours=1)
        async with SessionLocal() as db:
            onu_ids = []
            for i in range(1, 5):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=f"R3{tag}{i}")
                db.add(onu)
                await db.flush()
                onu_ids.append(onu.id)
            # Bucket A: 4 ONU terukur.
            for oid in onu_ids:
                db.add(OnuTrafficHistory(onu_id=oid, sampled_at=bucket_a,
                                         in_octets=0, out_octets=0,
                                         in_bps=1000, out_bps=1000))
            # Bucket B: 3 baris tanpa laju + 1 lonjakan terukur. Cakupan
            # terukur = 1 (< separuh 4) sehingga bucket harus dibuang;
            # hitungan baris lama memberi cakupan 4 dan lonjakan lolos.
            for oid in onu_ids[:3]:
                db.add(OnuTrafficHistory(onu_id=oid, sampled_at=bucket_b,
                                         in_octets=0, out_octets=0,
                                         in_bps=None, out_bps=None))
            db.add(OnuTrafficHistory(onu_id=onu_ids[3], sampled_at=bucket_b,
                                     in_octets=0, out_octets=0,
                                     in_bps=9_000_000, out_bps=9_000_000))
            await db.commit()
        async with SessionLocal() as db:
            rows = await graph_data_service._series_rows_raw(
                db, "traffic", now - timedelta(hours=3), now + timedelta(minutes=1),
                onu_ids, 60)
            covered = graph_data_service._covered_buckets(rows)
            assert len(rows) == 2
            assert len(covered) == 1
            assert int(covered[0][1]) == 1000
    finally:
        await _cleanup(tag)
