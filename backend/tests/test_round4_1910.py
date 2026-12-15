"""Jalan 2026-12-03 19:10: rotasi backend area C (job/worker) + D (integrasi).

Temuan yang dikunci tes ini:
1. Rx ONU online is not terhapus status transien unknown / walk parsial
   per-PON; kembali online dengan optik kosong mengantre refresh optik.
2. Cermin provisioning SNMP is not menghapus VLAN/tautan profil pada
   walk parsial (penjaga VLAN + katalog per arah + resolusi gagal).
3. Inventaris/backup dibaca menunggu prompt; prompt gagal = gagal jujur.
4. _send_config memeriksa keluaran exit (sukses palsu tertutup).
5. Fencing worker: token klaim diteruskan, zombie is not menjalankan
   handler, pembatalan pra-eksekusi bersyarat klaim.
6. Timeout connect transport menutup koneksi yang belakangan berhasil.
7. Metadata SNMP ber-serial None is not diterapkan.
8. push_delete VLAN mengunci baris FOR UPDATE.
"""
import asyncio
import time
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import delete, select, text

from app.core.db import SessionLocal, engine
from app.drivers.types import (
    OnuMetadataSample, OnuProvisioning, OnuStatusSample, OpticalSample,
    OltProvisioning, TrafficProfile,
)
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu, OnuSignalHistory
from app.models.user import User
from app.models.vlan import Vlan
from app.services import onboarding_sync, sync_service

OPTICAL = {"rx_power_dbm": -22.44, "tx_power_dbm": 2.1, "olt_rx_power_dbm": -29.37,
           "temperature_c": 45.0, "voltage_v": 3.3, "bias_current_ma": 12.0}


async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


class _StatusDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_onu_status(self):
        return self.samples


class _OpticalDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_optical(self, slot, port):
        return self.samples


class _MetadataDriver:
    def __init__(self, samples):
        self.samples = samples

    async def fetch_onu_metadata(self):
        return self.samples


async def _fixture(tag: str, pons=((1, 1),)):
    async with SessionLocal() as db:
        user = User(username=f"r{tag}", full_name="r", password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r{tag}", host="192.0.2.51", vendor="zte", model="C320",
                  cli_username="x", cli_password_enc=b"x", snmp_community_enc=b"x",
                  owner_id=user.id, pon_port_count=8,
                  cli_port=24000 + int(tag, 16) % 9000)
        db.add(olt)
        await db.flush()
        ids = {}
        for slot, port in pons:
            pon = PonPort(olt_id=olt.id, slot=slot, port=port)
            db.add(pon)
            await db.flush()
            for i in (1, 2):
                onu = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=i,
                          serial_number=f"R{tag}{slot}{port}{i}",
                          status="online", config_state="success", **OPTICAL)
                db.add(onu)
                await db.flush()
                ids[(slot, port, i)] = onu.id
        await db.commit()
        return olt.id, user.id, ids


async def _cleanup(olt_id: int, user_id: int) -> None:
    async with SessionLocal() as db:
        onu_ids = (await db.execute(select(Onu.id).where(Onu.olt_id == olt_id))).scalars().all()
        if onu_ids:
            await db.execute(delete(OnuSignalHistory).where(OnuSignalHistory.onu_id.in_(onu_ids)))
        from app.models.activity_log import ActivityLog
        await db.execute(delete(ActivityLog).where(ActivityLog.olt_id == olt_id))
        await db.execute(delete(Job).where(Job.olt_id == olt_id))
        await db.execute(delete(Onu).where(Onu.olt_id == olt_id))
        from app.models.speed_profile import SpeedProfile
        await db.execute(delete(SpeedProfile).where(SpeedProfile.olt_id == olt_id))
        await db.execute(delete(Vlan).where(Vlan.olt_id == olt_id))
        await db.execute(delete(PonPort).where(PonPort.olt_id == olt_id))
        await db.execute(delete(Olt).where(Olt.id == olt_id))
        await db.execute(delete(User).where(User.id == user_id))
        await db.commit()


# --- 1a: flap unknown mempertahankan Rx; down pasti tetap mengosongkan ---

async def test_unknown_flap_keeps_rx_and_definite_down_clears():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        samples = [
            OnuStatusSample(slot=1, port=1, onu_id=1, status="unknown"),
            OnuStatusSample(slot=1, port=1, onu_id=2, status="los"),
        ]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            await sync_service.sync_onu_status(db, olt, _StatusDriver(samples))
            await db.commit()
        async with SessionLocal() as db:
            flap = await db.get(Onu, ids[(1, 1, 1)])
            down = await db.get(Onu, ids[(1, 1, 2)])
        assert flap.status == "unknown"
        assert float(flap.rx_power_dbm) == OPTICAL["rx_power_dbm"]
        assert flap.last_down_at is None  # unknown bukan bukti down
        assert down.status == "los" and down.rx_power_dbm is None
        assert down.last_down_at is not None
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


async def test_return_online_without_optical_enqueues_refresh():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids[(1, 1, 1)])
            onu.status = "los"
            for col in sync_service.OPTICAL_COLUMNS:
                setattr(onu, col, None)
            await db.commit()
        samples = [
            OnuStatusSample(slot=1, port=1, onu_id=1, status="online"),
            OnuStatusSample(slot=1, port=1, onu_id=2, status="online"),
        ]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_status(db, olt, _StatusDriver(samples))
            await db.commit()
        assert out["optical_refresh_enqueued"] is True
        async with SessionLocal() as db:
            jobs = (await db.execute(select(Job).where(
                Job.olt_id == olt_id, Job.job_type == "sync_onu_optical",
                Job.status == "pending"))).scalars().all()
        assert len(jobs) == 1
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 1b: walk parsial tanpa satu PON tidak menandai ONU PON itu ---

async def test_partial_walk_missing_pon_does_not_mark_absent():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag, pons=((1, 1), (1, 2)))
    try:
        # Walk hanya mewakili PON 1/1; ONU 1/2 hilang dari sampel.
        samples = [
            OnuStatusSample(slot=1, port=1, onu_id=1, status="online"),
            OnuStatusSample(slot=1, port=1, onu_id=2, status="online"),
        ]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_status(db, olt, _StatusDriver(samples))
            await db.commit()
        assert out["absent_marked_offline"] == 0
        async with SessionLocal() as db:
            other = await db.get(Onu, ids[(1, 2, 1)])
        assert other.status == "online"
        assert float(other.rx_power_dbm) == OPTICAL["rx_power_dbm"]
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 1c: sampel optik sah pada status unknown menulis Rx ---

async def test_optical_sample_on_unknown_status_writes_rx():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids[(1, 1, 1)])
            onu.status = "unknown"
            for col in sync_service.OPTICAL_COLUMNS:
                setattr(onu, col, None)
            await db.commit()
        samples = [OpticalSample(slot=1, port=1, onu_id=1, rx_power_dbm=-20.5,
                                 olt_rx_power_dbm=-27.0)]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_optical(db, olt, _OpticalDriver(samples))
            await db.commit()
        assert out["updated"] == 1 and out["skipped_offline"] == 0
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids[(1, 1, 1)])
        assert float(onu.rx_power_dbm) == -20.5
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 7: metadata serial None tidak diterapkan ---

async def test_metadata_without_serial_is_not_applied():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        samples = [OnuMetadataSample(slot=1, port=1, onu_id=1, serial_number=None,
                                     name="Nama Salah", description="zone_X odb_Y",
                                     onu_type="ALL-ONT")]
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            out = await sync_service.sync_onu_metadata_snmp(db, olt, _MetadataDriver(samples))
            await db.commit()
        assert out["serial_unverified_skipped"] == 1
        assert out["matched"] == 0
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids[(1, 1, 1)])
        assert onu.name is None and onu.description is None
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 2: penjaga cermin provisioning ---

class _ProvisioningDriver:
    def __init__(self, provisioning):
        self.provisioning = provisioning

    async def fetch_provisioning(self):
        return self.provisioning


async def test_provisioning_partial_walk_keeps_vlans_and_links():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        async with SessionLocal() as db:
            vlan = Vlan(olt_id=olt_id, vlan_id=15, name="V15", type="internet")
            db.add(vlan)
            await db.flush()
            onu = await db.get(Onu, ids[(1, 1, 1)])
            onu.service_vlan_ids = [15, 100]
            onu.vlan_id = vlan.id
            onu.upload_speed_profile_id = None
            onu.srv_profile_id = "UP-LAMA"
            await db.commit()
            vlan_db_id = vlan.id
        # Walk parsial: katalog dua arah terisi tetapi baris referensi
        # upload nol ter-decode, dan tidak ada baris VLAN ter-decode.
        provisioning = OltProvisioning(
            profiles=[TrafficProfile(name="DN-50M", direction="download", kbps=51200),
                      TrafficProfile(name="UP-50M", direction="upload", kbps=51200)],
            onus=[OnuProvisioning(slot=1, port=1, onu_id=1,
                                  download_profile="DN-50M", upload_profile=None,
                                  vlan_ids=[], distance_m=1200)],
            vlan_rows_decoded=0,
            profile_ref_rows={"download": 2, "upload": 0},
        )
        async with SessionLocal() as db:
            olt = await db.get(Olt, olt_id)
            onus = (await db.execute(select(Onu).where(Onu.olt_id == olt_id))).scalars().all()
            out = await onboarding_sync._provisioning_from_snmp(
                db, olt, _ProvisioningDriver(provisioning), list(onus), datetime.now(UTC))
            await db.commit()
        assert out["vlan_mirror_skipped"] is True
        async with SessionLocal() as db:
            onu = await db.get(Onu, ids[(1, 1, 1)])
        assert onu.service_vlan_ids == [15, 100]
        assert onu.vlan_id == vlan_db_id
        assert onu.srv_profile_id == "UP-LAMA"  # arah upload tidak disentuh
        assert onu.download_speed_profile_id is not None  # arah download jalan
        assert onu.distance_m == 1200
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 4: keluaran exit ber-%Error menggagalkan _send_config ---

async def test_send_config_exit_error_is_failure():
    from app.drivers.zte_c320 import ZteC320Driver

    class FakeCli:
        async def send_command(self, command: str) -> str:
            if command == "exit":
                return "%Error 20203: Invalid input detected at '^' marker."
            return "ZXAN(config)#"

    driver = ZteC320Driver.__new__(ZteC320Driver)
    result = await driver._send_config(
        FakeCli(), ["interface gpon-onu_1/1/1:1"], persist=False)
    assert result.success is False
    assert "exit" in result.message


# --- 3: inventaris prompt gagal = gagal jujur ---

async def test_inventory_prompt_failure_raises():
    from app.drivers.zte_c320 import ZteC320Driver

    class FakeCli:
        async def show(self, command: str, read_timeout: float = 60) -> str:
            raise TimeoutError("prompt not found")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

    driver = ZteC320Driver.__new__(ZteC320Driver)
    driver._open_cli = lambda: FakeCli()
    with pytest.raises(TimeoutError):
        await driver.fetch_inventory()


# --- 5: fencing worker ---

async def test_cancel_claimed_does_not_cancel_new_claim():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        from app.repositories import job_repo
        token_new = datetime.now(UTC)
        async with SessionLocal() as db:
            job = Job(job_type="sync_onu_status", olt_id=olt_id, status="running", run_after=token_new,
                      started_at=token_new, attempts=1, max_attempts=3)
            db.add(job)
            await db.commit()
            job_id = job.id
        # Zombie dengan token lama mencoba membatalkan.
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            ok = await job_repo.cancel_claimed(
                db, job, "zombie", started_at=datetime(2020, 1, 1, tzinfo=UTC))
        assert ok is False
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.status == "running"
            ok = await job_repo.cancel_claimed(
                db, job, "klaim sah", started_at=token_new)
        assert ok is True
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.status == "cancelled"
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


async def test_run_job_zombie_token_skips_handler(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        from app.worker import main as worker_main
        token_new = datetime.now(UTC)
        async with SessionLocal() as db:
            job = Job(job_type="sync_onu_status", olt_id=olt_id, status="running", run_after=token_new,
                      started_at=token_new, attempts=1, max_attempts=3)
            db.add(job)
            await db.commit()
            job_id = job.id
        called = []

        async def fake_execute(*_a, **_k):
            called.append(True)

        monkeypatch.setattr(worker_main, "_execute_with_heartbeat", fake_execute)
        await worker_main.run_job(job_id, olt_id, datetime(2020, 1, 1, tzinfo=UTC))
        assert called == []
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            assert job.status == "running"  # klaim baru tidak disentuh
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()


# --- 6: koneksi telat sesudah timeout connect ditutup ---

@pytest.mark.parametrize("module_name,cls_name", [
    ("app.drivers.transport.ssh", "SshTransport"),
    ("app.drivers.transport.telnet", "TelnetTransport"),
])
async def test_late_connect_is_disconnected(monkeypatch, module_name, cls_name):
    import importlib
    module = importlib.import_module(module_name)
    disconnected = []

    class LateConn:
        def disconnect(self):
            disconnected.append(True)

    def slow_connect(**_params):
        time.sleep(0.3)
        return LateConn()

    monkeypatch.setattr(module, "ConnectHandler", slow_connect)
    monkeypatch.setattr(module, "CONNECT_TIMEOUT_S", 0.05)
    transport = getattr(module, cls_name)(
        host="192.0.2.1", username="u", password="p", port=22)
    with pytest.raises(Exception):
        await transport.connect()
    # Tunggu sampai callback koneksi telat benar-benar berjalan,
    # bukan sleep tetap 0,6 detik (putaran 234 F): thread
    # slow_connect 0,3 detik di mesin terbebani bisa melewati
    # jendela tetap itu sehingga asersi gagal palsu bergantung
    # beban mesin. Polling bertenggat menilai keadaan yang
    # ditunggu, bukan jam dinding.
    deadline = asyncio.get_running_loop().time() + 5.0
    while disconnected != [True] \
            and asyncio.get_running_loop().time() < deadline:
        await asyncio.sleep(0.02)
    assert disconnected == [True]


# --- 8: push_delete mengunci baris VLAN ---

async def test_push_delete_locks_vlan_row(monkeypatch):
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    olt_id, user_id, ids = await _fixture(tag)
    try:
        from app.drivers.types import DriverResult
        from app.services import vlan_service
        async with SessionLocal() as db:
            vlan = Vlan(olt_id=olt_id, vlan_id=77, name="V77", type="internet")
            db.add(vlan)
            await db.flush()
            job = Job(job_type="delete_vlan", olt_id=olt_id, status="running", run_after=datetime.now(UTC),
                      payload={"vlan_db_id": vlan.id}, attempts=1, max_attempts=3,
                      created_by=user_id)
            db.add(job)
            await db.commit()
            vlan_id, job_id = vlan.id, job.id

        class FakeDriver:
            async def delete_vlan(self, vlan_id):
                return DriverResult(success=True, raw_command="no vlan 77",
                                    raw_output="ok")

        seen_lock = []
        real_ensure = vlan_service._ensure_unused

        async def spy_ensure(db, vlan, reason="delete"):
            # Baris terkunci FOR UPDATE transaksi ini: transaksi lain yang
            # mencoba FOR UPDATE NOWAIT harus gagal.
            async with SessionLocal() as other:
                try:
                    await other.execute(
                        select(Vlan).where(Vlan.id == vlan.id)
                        .with_for_update(nowait=True))
                    seen_lock.append(False)
                except Exception:
                    seen_lock.append(True)
                    await other.rollback()
            return await real_ensure(db, vlan, reason=reason)

        monkeypatch.setattr(vlan_service, "_ensure_unused", spy_ensure)
        async with SessionLocal() as db:
            job = await db.get(Job, job_id)
            out = await vlan_service.push_delete(db, job, FakeDriver())
            await db.commit()
        assert out["debug_log"]
        assert seen_lock and all(seen_lock)
        async with SessionLocal() as db:
            assert await db.get(Vlan, vlan_id) is None
    finally:
        await _cleanup(olt_id, user_id)
        await engine.dispose()
