"""Putaran 56 rotasi C (job/worker) + D (integrasi device).

- Sisa putaran 55: trio IPv4 statis menolak gateway yang sama
  dengan alamat network/broadcast subnetnya (gateway semacam itu
  is not pernah menjawab ARP sebagai host, trio installed tetapi
  ONU is not terjangkau). Pengecualian /31 dan /32 dipertahankan.
- redact_job meredaksi result.raw_output for semua pembaca,
  sama seperti raw_command: teks device hasil test_connection
  is not boleh mengembalikan Value rahasia lewat JobOut hanya
  karena redaksi sumbernya lolos. Tampilan config utuh manager
  (output/running_config diagnostik) is not berubah.
- Scrub payload housekeeping berlaku semua tipe job terminal
  dengan saringan kunci rahasia: payload tipe di luar daftar lama
  (tr069_set_params, onu_mode) yang membawa rahasia ikut
  dikosongkan permanen, payload tanpa petunjuk rahasia tidak
  ditandai dan is not terhitung.
- find_device_id punya batas waktu total: NBI yang menerima
  koneksi tetapi is not pernah menjawab is not menahan pemanggil
  belasan permintaan kali 10 seconds; kehabisan anggaran menjawab
  AcsError sesaat, not None "not registered".
- Jalur penolakan sesi worker is not lagi meledak MissingGreenlet
  after rollback: _defer_expired menerima Value polos tangkapan
  run_job, jadi penundaan tanpa penalti benar-benar terjadi.
- Kedaluwarsa penundaan memakai DeferExpiredError, bukan
  DriverError: queue yang is not bergerak not bukti OLT tidak
  terjangkau dan is not menandai OLT sehat unreachable.
- Sesi CLI baca live proses API terdaftar kunci shared dan
  terlihat penilaian penolakan sesi worker.
- Fencing dicek ulang after lock_olt recheck dan heartbeat
  berjalan selama recheck: eksekusi zombie is not menjalankan
  handler bersamaan klaim penggantinya.
- Stale-release job tulis konfigurasi yang habis percobaan
  menandai baris ONU belum terverifikasi (last_sync_at kosong)
  plus activity log divergensi.
- Scheduler worker only berjalan di satu proses pemimpin
  (kunci advisory kepemimpinan).
- Lapis D: delete-device memakai cadangan Management IP (F660),
  tambah of ACL rule FiberHome memulihkan snapshot tersimpan pada
  retry, resolusi device jalur request berbatas waktu total,
  daftar task pending unreadable is not lagi dianggap tidak
  ada duplikat, redirect 3xx NBI not sukses, kunci instance
  ACS aneh dilewati, push TR-069 menghormati penonaktifan fitur.
- Lapis D driver: fetch_interfaces jatuh ke probe saat nama SNMP
  menghasilkan nol baris, fallback timing port-status membuka
  sesi baru, parser unconfigured melewati token posisi raksasa,
  teks metadata berbatas lebar kolom, speed profile minimum
  64 kbps, fallback ifDescr oper state PON berdasarkan hasil
  pemetaan, inventaris membuka sesi baru after timeout PON,
  parser ip-host bersama menerima kedua bentuk render, builder
  Management IP statis menolak gateway kosong, pasangan PPPoE
  derive diadopsi utuh dan IP broadcast ditolak.
"""

import time
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import delete, select, text, update

from app.core.db import (
    SessionLocal,
    cli_read_lock_held,
    cli_read_session,
    device_key,
    engine,
    scheduler_leadership,
)
from app.core.exceptions import DeferExpiredError, DriverError, SessionRefusedError
from app.core.ipv4 import StaticIpv4Error, normalize_static_ipv4
from app.core.security import encrypt_secret
from app.drivers import onu_report
from app.drivers import zte_c320 as drv
from app.drivers.errors import CommandValidationError
from app.drivers.zte_onu_actions import (
    build_mgmt_ip_host,
    build_mgmt_ip_host_upsert,
)
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import job_repo
from app.services import genieacs_service as acs
from app.services import housekeeping_service as hk
from app.services import tr069_service
from app.services.job_service import redact_job
from app.worker import main as worker

# ------------------------------------------------- gateway network/broadcast

@pytest.mark.parametrize("gw", [
    "198.51.100.0",    # alamat network /24
    "198.51.100.255",  # broadcast /24
    "198.51.100.128",  # alamat network /25
    "198.51.100.127",  # broadcast /25 (IP .10 di separuh bawah)
])
def test_gateway_jaringan_atau_broadcast_ditolak(gw):
    mask = "255.255.255.128" if gw.endswith((".128", ".127")) \
        else "255.255.255.0"
    with pytest.raises(StaticIpv4Error):
        normalize_static_ipv4("198.51.100.10", mask, gw)


def test_gateway_31_tetap_sah():
    # /31: kedua alamat host sah (RFC 3021), gateway adalah alamat
    # satunya yang secara teknis alamat network/broadcast /31.
    ip, _mask, gw = normalize_static_ipv4(
        "198.51.100.1", "255.255.255.254", "198.51.100.0")
    assert (ip, gw) == ("198.51.100.1", "198.51.100.0")


def test_gateway_32_tetap_sah():
    assert normalize_static_ipv4(
        "198.51.100.10", "255.255.255.255", "203.0.113.1")[2] == "203.0.113.1"


# ------------------------------------------------- redact_job raw_output

def _job(result, job_type="test_connection", payload=None):
    now = datetime.now(UTC)
    return SimpleNamespace(
        id=1, job_type=job_type, status="success", olt_id=1, onu_id=None,
        payload=payload or {}, result=result, error_message=None,
        error_code=None, attempts=1, max_attempts=3, priority=100,
        created_by=None, created_at=now, started_at=now, finished_at=now,
        run_after=now, duration_ms=1, locked_at=None, locked_by=None)


def _viewer(role):
    return SimpleNamespace(id=1, role=role)


@pytest.mark.parametrize("role", ["superadmin", "admin", "user"])
def test_redact_job_raw_output_tersensor_semua_pembaca(role):
    job = _job({"raw_output": "snmp-server community rahasia123 ro",
                "raw_command": "show version"})
    out = redact_job(job, _viewer(role))
    assert "rahasia123" not in out.result["raw_output"]
    assert "<REDACTED>" in out.result["raw_output"]


def test_redact_job_output_diagnostik_manager_tetap_utuh():
    """Keputusan pemilik: view running menampilkan config utuh
    for manager; redaksi raw_output is not boleh menyentuhnya."""
    job = _job({"output": "pppoe 1 nat enable user u password rahasia123",
                "view": "running"},
               job_type="read_onu_running_config")
    out = redact_job(job, _viewer("admin"))
    assert "rahasia123" in out.result["output"]
    out_user = redact_job(job, _viewer("user"))
    assert out_user.result["output"] is None


# ------------------------------------------------- scrub payload semua tipe

async def _db_up() -> bool:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


@pytest.mark.asyncio
async def test_scrub_payload_semua_tipe_job():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(hours=2)
    async with SessionLocal() as db:
        user = User(username=f"r56_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r56_{tag}", host="192.0.2.30", vendor="zte",
                  model="C320", cli_username="x", cli_password_enc=b"x",
                  snmp_community_enc=b"x", owner_id=user.id,
                  pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        # Tipe di luar daftar lama dengan rahasia bersarang.
        secret_job = Job(
            job_type="authorize_onu", olt_id=olt.id, status="success",
            run_after=old, finished_at=old,
            payload={"fields": {"pppoe_password": "rahasia123"},
                     "vlan_id": 100})
        # Payload tanpa petunjuk rahasia: tidak ditandai, tidak terhitung.
        plain_job = Job(
            job_type="sync_onu_status", olt_id=olt.id, status="success",
            run_after=old, finished_at=old, payload={"vlan_id": 100})
        db.add_all([secret_job, plain_job])
        await db.commit()
        ids = {"user": user.id, "olt": olt.id,
               "jobs": [secret_job.id, plain_job.id]}
    try:
        async with SessionLocal() as db:
            scrubbed = await hk.scrub_sensitive_job_results(db)
        assert scrubbed >= 1
        async with SessionLocal() as db:
            secret_job = await db.get(Job, ids["jobs"][0])
            plain_job = await db.get(Job, ids["jobs"][1])
            assert secret_job.payload["fields"]["pppoe_password"] is None
            assert secret_job.payload["vlan_id"] == 100
            assert secret_job.payload["sensitive_scrubbed"] is True
            assert "sensitive_scrubbed" not in plain_job.payload
    finally:
        async with SessionLocal() as db:
            await db.execute(delete(Job).where(Job.id.in_(ids["jobs"])))
            await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
            await db.execute(delete(User).where(User.id == ids["user"]))
            await db.commit()


# ------------------------------------------------- batas waktu find_device_id

def _client(handler):
    return acs.GenieAcsClient("http://nbi.test",
                              transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_find_device_id_anggaran_habis_jujur():
    """NBI lambat di setiap permintaan: pencarian berhenti pada
    anggarannya dengan AcsError sesaat, not menjalankan semua
    strategi sampai belasan permintaan."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        time.sleep(0.05)
        return httpx.Response(500, json={"error": "lambat"})

    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler).find_device_id(
            "ZTEGC18DB646", budget_s=0.04)
    assert excinfo.value.transient is True
    assert "timed out" in str(excinfo.value)
    # Anggaran 0,04 detik habis sesudah permintaan pertama (tidur
    # 0,05 detik): pencarian berhenti di pemeriksaan anggaran
    # berikutnya, bukan menjalankan semua strategi. (Anggaran
    # diperkecil putaran 72 E: fase serial kini satu query
    # gabungan, jadi anggaran lama 0,12 detik tidak lagi habis
    # di tengah pencarian dua permintaan ini.)
    assert calls["n"] <= 4


@pytest.mark.asyncio
async def test_find_device_id_anggaran_cukup_tetap_menemukan():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{
            "_id": "D476EA-F660-ZTENQCPG2G19054",
            "InternetGatewayDevice": {
                "DeviceInfo": {"SerialNumber": {"_value": "ZTENQCPG2G19054"}},
                "ManagementServer": {"ConnectionRequestURL": {
                    "_value": "http://10.111.193.110:58000"}},
            },
        }])

    found = await _client(handler).find_device_id(
        "ZTEGC18DB646", "10.111.193.110", budget_s=5.0)
    assert found == "D476EA-F660-ZTENQCPG2G19054"


# --------------------------------------- penundaan sesi sesudah rollback

class _ExpiredJob:
    """Job yang atributnya kedaluwarsa rollback: akses sinkron apa
    pun meledak seperti MissingGreenlet di produksi."""

    @property
    def created_at(self):
        raise RuntimeError("MissingGreenlet simulasi")

    @property
    def olt_id(self):
        raise RuntimeError("MissingGreenlet simulasi")

    @property
    def id(self):
        raise RuntimeError("MissingGreenlet simulasi")


class _ScalarDb:
    async def scalar(self, _stmt):
        return None


@pytest.mark.asyncio
async def test_defer_expired_nilai_polos_tidak_menyentuh_job_kedaluwarsa():
    now = datetime.now(UTC)
    assert await worker._defer_expired(
        _ScalarDb(), _ExpiredJob(), worker.WRITE_CLI_JOBS,
        created_at=now - timedelta(minutes=31), olt_id=5,
        job_id=9) is True
    assert await worker._defer_expired(
        _ScalarDb(), _ExpiredJob(), worker.WRITE_CLI_JOBS,
        created_at=now - timedelta(minutes=5), olt_id=5,
        job_id=9) is False


@pytest.mark.asyncio
async def test_defer_expired_bukan_bukti_konektivitas():
    """Kedaluwarsa penundaan is not menandai OLT unreachable;
    DriverError dari job pemilik status tetap menandai."""
    class _Db:
        def __init__(self):
            self.olt = SimpleNamespace(status="online", last_error=None)
            self.get_calls = 0

        async def get(self, _model, _id, populate_existing=False):
            self.get_calls += 1
            return self.olt

        async def execute(self, stmt):
            if getattr(stmt, "is_update", False) and stmt.table.name == "olts":
                # Penanda unreachable UPDATE dua kolom (591): terapkan ke
                # namespace OLT palsu seperti mutasi instance lama.
                for column, value in stmt._values.items():
                    if column.key != "updated_at":
                        setattr(self.olt, column.key,
                                getattr(value, "value", value))
                return SimpleNamespace(rowcount=1)
            return SimpleNamespace(rowcount=0, first=lambda: None)

    def _job():
        return SimpleNamespace(
            job_type="sync_olt_metrics", attempts=1, max_attempts=3,
            onu_id=None, olt_id=5, id=7, created_by=None)

    db = _Db()
    message = await worker._apply_failure_outcome(
        db, _job(), DeferExpiredError("Penundaan job melewati batas"))
    assert message == "Penundaan job melewati batas"
    assert db.get_calls == 0
    assert db.olt.status == "online"

    db2 = _Db()
    await worker._apply_failure_outcome(
        db2, _job(), DriverError("device is not menjawab"))
    assert db2.olt.status == "unreachable"


async def _seed_olt_job(tag, *, job_type="sync_unconfigured",
                        status="running", attempts=1, max_attempts=3,
                        token=None, locked_at=None, onu=False):
    """Baris user+OLT(+PON+ONU)+job for tes DB worker putaran 56."""
    now = datetime.now(UTC)
    async with SessionLocal() as db:
        user = User(username=f"r56c_{tag}", full_name=tag,
                    password_hash="x", role="admin")
        db.add(user)
        await db.flush()
        olt = Olt(name=f"r56c_{tag}", host="192.0.2.31", vendor="zte",
                  model="C320", cli_username="x",
                  cli_password_enc=encrypt_secret("x"),
                  snmp_community_enc=encrypt_secret("x"),
                  owner_id=user.id, pon_port_count=16,
                  cli_port=20000 + int(tag, 16) % 40000)
        db.add(olt)
        await db.flush()
        onu_id = None
        pon_id = None
        if onu:
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            pon_id = pon.id
            onu_row = Onu(olt_id=olt.id, pon_port_id=pon.id, onu_index=1,
                          serial_number=f"ZTEG{tag.upper()}",
                          config_state="success", last_sync_at=now)
            db.add(onu_row)
            await db.flush()
            onu_id = onu_row.id
        job = Job(job_type=job_type, olt_id=olt.id, onu_id=onu_id,
                  status=status, attempts=attempts,
                  max_attempts=max_attempts, run_after=now,
                  started_at=token, locked_at=locked_at or now,
                  # Handler klaim ini sudah jalan (semantik putaran
                  # 179 C3, diselaraskan putaran 180 F): penanda
                  # NULL kini berarti klaim yatim pra-handler.
                  handler_started_at=token,
                  locked_by="tes", payload={})
        db.add(job)
        await db.commit()
        return {"user": user.id, "olt": olt.id, "job": job.id,
                "onu": onu_id, "pon": pon_id}


async def _cleanup_seed(ids):
    async with SessionLocal() as db:
        await db.execute(delete(ActivityLog).where(
            ActivityLog.job_id == ids["job"]))
        await db.execute(delete(Job).where(Job.id == ids["job"]))
        if ids["onu"]:
            await db.execute(delete(Onu).where(Onu.id == ids["onu"]))
        if ids["pon"]:
            await db.execute(delete(PonPort).where(
                PonPort.id == ids["pon"]))
        await db.execute(delete(Olt).where(Olt.id == ids["olt"]))
        await db.execute(delete(User).where(User.id == ids["user"]))
        await db.commit()


@pytest.mark.asyncio
async def test_penolakan_sesi_ditunda_tanpa_penalti_sesudah_rollback(
        monkeypatch):
    """Regresi MissingGreenlet: handler query DB dulu (autobegin),
    lalu sesi ditolak; rollback mengedaluarsakan job, tetapi jalur
    penundaan must be tetap mengantre ulang tanpa penalti."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    token = datetime.now(UTC)
    ids = await _seed_olt_job(tag, token=token)
    try:
        async def refusing_handler(db, job, olt, driver):
            await db.scalar(select(1))
            raise SessionRefusedError("sesi is rejected device")

        monkeypatch.setitem(worker.HANDLERS, "sync_unconfigured",
                            refusing_handler)
        # Hitungan sesi dikunci device_key device (host+port),
        # bukan id baris OLT: kunci int lama tidak pernah mengenai
        # probe worker sesudah kunci per device diperkenalkan.
        dkey = device_key("192.0.2.31", ids["olt"],
                          20000 + int(tag, 16) % 40000, 161)
        worker._cli_sessions[dkey] = 1
        try:
            await worker.run_job(ids["job"], ids["olt"], token)
        finally:
            worker._cli_sessions.pop(dkey, None)
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert job.status == "pending"
            assert job.attempts == 0
            assert job.error_code is None
    finally:
        await _cleanup_seed(ids)


@pytest.mark.asyncio
async def test_fencing_dicek_ulang_sesudah_kunci_olt(monkeypatch):
    """Klaim berpindah selagi menunggu lock_olt: handler zombie
    is not boleh jalan."""
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    token = datetime.now(UTC)
    other_token = token + timedelta(seconds=30)
    ids = await _seed_olt_job(tag, token=token)
    try:
        called = {"n": 0}

        async def handler(db, job, olt, driver):
            called["n"] += 1
            return {}

        async def fake_lock(db, olt_id, timeout_ms=None):
            async with SessionLocal() as sdb:
                await sdb.execute(update(Job).where(
                    Job.id == ids["job"]).values(
                    started_at=other_token))
                await sdb.commit()
            # Putaran 109: recheck memakai try_lock_olt.
            return await db.get(Olt, olt_id), True

        monkeypatch.setitem(worker.HANDLERS, "sync_unconfigured",
                            handler)
        monkeypatch.setattr(worker.olt_repo, "try_lock_olt", fake_lock)
        await worker.run_job(ids["job"], ids["olt"], token)
        assert called["n"] == 0
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            assert job.status == "running"
            assert job.started_at == other_token
    finally:
        await _cleanup_seed(ids)


@pytest.mark.asyncio
async def test_stale_release_job_tulis_menandai_divergensi():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    tag = uuid.uuid4().hex[:8]
    old = datetime.now(UTC) - timedelta(minutes=30)
    ids = await _seed_olt_job(tag, job_type="tr069_push", attempts=3,
                              max_attempts=3, token=old, locked_at=old,
                              onu=True)
    try:
        async with SessionLocal() as db:
            await job_repo.release_stale_locks(db, timedelta(minutes=5))
        async with SessionLocal() as db:
            job = await db.get(Job, ids["job"])
            onu = await db.get(Onu, ids["onu"])
            assert job.status == "failed"
            assert job.error_code == "WorkerDied"
            assert onu.last_sync_at is None
            assert onu.config_state == "success"
            log_row = await db.scalar(select(ActivityLog).where(
                ActivityLog.job_id == ids["job"],
                ActivityLog.action == "onu.write.worker_died"))
            assert log_row is not None
    finally:
        await _cleanup_seed(ids)


@pytest.mark.asyncio
async def test_sesi_baca_live_terlihat_penilaian_worker():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    olt_id = 987_654_321 % 2**31
    # Pendaftaran dan probe memakai device_key device yang sama
    # seperti produksi (host+port), bukan id mentah.
    dkey = device_key("192.0.2.99", olt_id, 22, 161)
    async with SessionLocal() as db:
        assert await cli_read_lock_held(db, dkey) is False
        async with cli_read_session(dkey):
            assert await cli_read_lock_held(db, dkey) is True
            assert await worker._other_cli_activity(
                db, olt_id, 424242, host="192.0.2.99",
                cli_port=22, snmp_port=161) is True
        assert await cli_read_lock_held(db, dkey) is False


@pytest.mark.asyncio
async def test_kepemimpinan_scheduler_satu_proses():
    if not await _db_up():
        pytest.skip("Postgres unreachable")
    async with scheduler_leadership() as first:
        assert first is True
        async with scheduler_leadership() as second:
            assert second is False
    async with scheduler_leadership() as again:
        assert again is True


# --------------------------------- delete-device cadangan IP manajemen

@pytest.mark.asyncio
async def test_delete_device_memakai_cadangan_ip_manajemen(monkeypatch):
    """ONU gaya F660: serial pabrik is not cocok serial GPON dan id
    ACS has not been saved. Tanpa Management IP pencarian serial gagal
    dan job menjawab device sudah is not ada padahal masih ada."""
    from unittest.mock import AsyncMock

    deleted = []

    class _Client:
        async def find_device_id(self, serial, mgmt_ip=None, **_kw):
            return "DEV-F660" if mgmt_ip == "10.111.193.110" else None

        async def get_device(self, device_id, timeout=10.0):
            return {"_id": device_id}

        def serial_matches(self, _serial, _raw):
            return False

        def ip_matches(self, mgmt_ip, _raw):
            return mgmt_ip == "10.111.193.110"

        async def delete_device(self, device_id):
            deleted.append(device_id)

    onu = SimpleNamespace(
        id=1, olt_id=2, deleted_at=None, serial_number="ZTEGC18DB646",
        genieacs_device_id=None, ip_address="10.111.193.110",
        config_method="tr069")
    job = SimpleNamespace(id=3, onu_id=1, job_type="tr069_delete_device",
                          created_by=None, payload={})

    class _Db:
        async def get(self, _model, _id):
            return onu

        async def scalar(self, stmt):
            # Penjaga kepemilikan device (putaran 316): tidak
            # ada pemegang lain, IP manajemen tepat satu ONU.
            return 1 if "count" in str(stmt).lower() else None

    monkeypatch.setattr(tr069_service, "_client",
                        AsyncMock(return_value=_Client()))
    monkeypatch.setattr(tr069_service, "log_activity", AsyncMock())
    result = await tr069_service.run_acs_action(_Db(), job)
    assert deleted == ["DEV-F660"]
    assert "deleted" in result["message"]


# ------------------------------------------------- GenieACS kejujuran galat

def test_instances_kunci_aneh_dilewati():
    node = {
        "2": {"_value": 1},
        "10": {"_value": 1},
        "²": {"_value": 1},
        "9" * 5000: {"_value": 1},
        "_writable": True,
        "abc": {"_value": 1},
    }
    assert [k for k, _v in acs._instances(node)] == ["2", "10"]


@pytest.mark.asyncio
async def test_nbi_redirect_bukan_sukses():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"Location": "/login"})

    client = _client(handler)
    with pytest.raises(acs.AcsError) as excinfo:
        await client.reboot("DEV-1")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_pending_task_tidak_terbaca_bukan_tidak_ada_duplikat():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "nbi rusak"})

    client = _client(handler)
    with pytest.raises(acs.AcsError):
        await client.factory_reset("DEV-1")


@pytest.mark.asyncio
async def test_pending_task_terdeteksi_tidak_dikirim_ulang():
    calls = {"post": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            # Baris task GenieACS selalu membawa device pemiliknya
            # (putaran 140 D1 memverifikasinya).
            return httpx.Response(200, json=[
                {"name": "factoryReset", "device": "DEV-1"}])
        calls["post"] += 1
        return httpx.Response(200, json={})

    client = _client(handler)
    assert await client.factory_reset("DEV-1") is True
    assert calls["post"] == 0


@pytest.mark.asyncio
async def test_verified_device_anggaran_total():
    import asyncio as _asyncio

    class _Client:
        async def get_device(self, device_id, timeout=10.0):
            await _asyncio.sleep(0.1)
            return {"_id": device_id}

        def serial_matches(self, _s, _r):
            return False

        def ip_matches(self, _i, _r):
            return False

        async def find_device_id(self, *_a, **_kw):
            raise AssertionError("anggaran must be habis sebelum pencarian")

    onu = SimpleNamespace(genieacs_device_id="DEV-1",
                          serial_number="ZTEG12345678")
    with pytest.raises(acs.AcsError):
        await tr069_service._verified_device(
            _Client(), onu, None, budget_s=0.05)


@pytest.mark.asyncio
async def test_push_tr069_fitur_nonaktif_gagal_permanen(monkeypatch):
    from unittest.mock import AsyncMock

    from app.core.exceptions import ForbiddenError

    onu = SimpleNamespace(id=1, onu_index=1, vlan_id=None,
                          serial_number="ZTEG12345678")
    pon = SimpleNamespace(slot=1, port=1)
    profile = SimpleNamespace(
        is_active=True, password_enc=None, vlan_mode="management",
        mgmt_vlan=100, acs_url="http://acs", username="u", name="P",
        mgmt_priority=2)
    job = SimpleNamespace(id=3, created_by=None,
                          payload={"profile_id": 5})

    class _Db:
        async def get(self, _model, _id):
            return profile

        async def scalar(self, _stmt):
            # Bacaan profil terkunci FOR SHARE (putaran 106).
            return profile

    driver = SimpleNamespace(set_tr069_profile=AsyncMock())
    monkeypatch.setattr(tr069_service, "_load_onu_pon",
                        AsyncMock(return_value=(onu, pon)))
    monkeypatch.setattr(tr069_service, "_resolve_mgmt_vlan",
                        AsyncMock(return_value=100))
    # Gerbang jalur inform putaran 169: Management IP VLAN 100
    # terpasang, jadi kegagalan yang diuji tetap ForbiddenError
    # klien ACS, bukan penolakan jalur inform.
    monkeypatch.setattr(tr069_service, "_installed_mgmt_vlan",
                        AsyncMock(return_value=100))
    monkeypatch.setattr(
        tr069_service, "_client",
        AsyncMock(side_effect=ForbiddenError("fitur dinonaktifkan")))
    with pytest.raises(ForbiddenError):
        await tr069_service.run_tr069_push(_Db(), job, driver)
    driver.set_tr069_profile.assert_not_awaited()


# ------------------------------------------------- ACL FiberHome retry

class _FhClient:
    """Simulasi firmware: addObject mereset semua Rule jadi kosong
    lalu membuat instance baru."""

    def __init__(self):
        self.rules = {
            "1": {"Enable": 1, "StartIp": "10.0.0.1", "EndIp": "10.0.0.9",
                  "Protocol": "TCP", "Interface": "WAN",
                  "Direction": 1, "WanPort": 0},
            "2": {"Enable": 0, "StartIp": "10.0.1.1", "EndIp": "10.0.1.9",
                  "Protocol": "UDP", "Interface": "WAN",
                  "Direction": 1, "WanPort": 0},
        }
        self.fail_rule2_once = True
        self.add_object_calls = 0

    def _tree(self):
        import copy

        return {"InternetGatewayDevice": {"X_FH_ACL": {
            "Enable": {"_value": "1"},
            "Rule": {idx: {k: {"_value": v} for k, v in rule.items()}
                     for idx, rule in copy.deepcopy(self.rules).items()},
        }}}

    async def get_device(self, device_id):
        return self._tree()

    async def refresh(self, device_id, object_name="", timeout=45.0):
        # Refresh subtree ACL sebelum snapshot (289 D3):
        # pohon fake ini selalu mutakhir.
        return False

    async def add_object(self, device_id, object_name):
        self.add_object_calls += 1
        new_idx = str(max(int(i) for i in self.rules) + 1)
        self.rules = {idx: {} for idx in self.rules}
        self.rules[new_idx] = {}
        return False

    async def set_params(self, device_id, params, timeout=15.0):
        for path, (value, _typ) in params.items():
            parts = path.split(".")
            idx, field = parts[-2], parts[-1]
            if idx == "2" and self.fail_rule2_once:
                self.fail_rule2_once = False
                raise acs.AcsError("nbi sesaat", transient=True)
            self.rules.setdefault(idx, {})[field] = value
        return False


@pytest.mark.asyncio
async def test_fh_acl_add_retry_memulihkan_snapshot_tersimpan():
    client = _FhClient()
    stored = {}

    async def store(snapshot):
        stored["snapshot"] = [[i, dict(f)] for i, f in snapshot]

    fields = {"action": "add", "enable": True, "start_ip": "10.0.2.1",
              "end_ip": "10.0.2.9", "protocol": "ALL", "interface": "WAN"}
    first = await acs.edit_fh_acl(
        client, "DEV-1", fields, snapshot_store=store)
    # Pemulihan aturan 2 gagal sesaat: aturan baru belum diisi.
    assert first["failed_transient"]
    assert client.rules["3"] == {}
    second = await acs.edit_fh_acl(
        client, "DEV-1", fields,
        saved_snapshot=stored["snapshot"], snapshot_store=store)
    assert second["sent"]
    assert client.rules["1"]["StartIp"] == "10.0.0.1"
    assert client.rules["2"]["StartIp"] == "10.0.1.1"
    assert client.rules["2"]["Enable"] == 0
    assert client.rules["3"]["StartIp"] == "10.0.2.1"
    assert client.add_object_calls == 1


@pytest.mark.asyncio
async def test_fh_acl_enable_tidak_terbaca_membatalkan_add():
    client = _FhClient()
    client.rules["1"]["Enable"] = "banana"
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(client, "DEV-1", {"action": "add"})
    assert client.add_object_calls == 0


@pytest.mark.asyncio
async def test_fh_rule_bool_tidak_dikenal_ditolak():
    client = _FhClient()
    with pytest.raises(acs.AcsError):
        await acs.edit_fh_acl(
            client, "DEV-1",
            {"action": "update", "index": 1, "enable": "banana"})


# ------------------------------------------------- parser dan driver D

def test_parse_unconfigured_token_raksasa_dilewati():
    output = (
        "gpon-onu_1/99999999999/1:1 ZTEG12345678 HG8145V5\n"
        "gpon-onu_1/2/1:3 ZTEG87654321 " + "X" * 80 + "\n"
        "gpon-onu_1/2/2:4 ZTEG11112222 HG8145V5\n"
    )
    rows = drv._parse_unconfigured(output)
    assert [(r.slot, r.port, r.serial_number) for r in rows] == [
        (2, 1, "ZTEG87654321"), (2, 2, "ZTEG11112222")]
    assert rows[0].onu_type is None
    assert rows[1].onu_type == "HG8145V5"


def test_metadata_teks_berlebih_tidak_terbaca():
    output = (
        "interface gpon-onu_1/2/1:1\n"
        f"  name {'N' * 101}\n"
        "  description pelanggan\n"
        "!\n"
        "interface gpon-onu_1/2/1:2\n"
        "  name pelanggan\n"
        f"  description {'D' * 513}\n"
        "!\n"
    )
    rows = drv._parse_onu_metadata(output)
    assert rows[(2, 1, 1)] == (None, "pelanggan")
    assert rows[(2, 1, 2)] == ("pelanggan", None)
    assert drv._bounded_onu_type("X" * 60) is None
    assert drv._bounded_onu_type("HG8145V5") == "HG8145V5"


@pytest.mark.asyncio
async def test_fetch_interfaces_nama_snmp_kosong_jatuh_ke_probe():
    from contextlib import asynccontextmanager

    from app.drivers.types import InterfaceStatus

    driver = object.__new__(drv.ZteC320Driver)
    driver._host = "192.0.2.1"
    driver._cli_port = 23

    @asynccontextmanager
    async def fake_cli():
        yield object()

    discovered = {"xgei_1/1/1": InterfaceStatus(name="xgei_1/1/1", link="up")}

    async def discover():
        return ["xgei_1/1/1"], [], discovered

    async def read_uplinks(names, groups, found, force=False):
        assert names == ["xgei_1/1/1"] and groups == []
        return list(found.values())

    driver._open_cli = fake_cli
    driver._discover_uplinks = discover
    driver._read_uplinks = read_uplinks
    rows = await driver.fetch_interfaces()
    assert [r.name for r in rows] == ["xgei_1/1/1"]


@pytest.mark.asyncio
async def test_port_status_fallback_membuka_sesi_baru():
    from contextlib import asynccontextmanager

    driver = object.__new__(drv.ZteC320Driver)

    class _Poisoned:
        async def show(self, _command):
            raise RuntimeError("prompt is unknowni")

        async def send_command(self, _command):
            raise RuntimeError("Sesi CLI cannot be reused")

    class _Fresh:
        async def send_command(self, _command):
            return "xgei_1/1/1 up"

    @asynccontextmanager
    async def fake_cli():
        yield _Fresh()

    driver._open_cli = fake_cli
    assert await driver._port_status(_Poisoned(), "xgei_1/1/1") == "xgei_1/1/1 up"


@pytest.mark.asyncio
async def test_create_traffic_profile_minimum_64():
    from contextlib import asynccontextmanager

    driver = object.__new__(drv.ZteC320Driver)

    @asynccontextmanager
    async def fake_cli():
        yield object()

    async def send_config(_cli, _commands, persist=True):
        from app.drivers.types import DriverResult

        return DriverResult(success=True, raw_command="", raw_output="")

    driver._open_cli = fake_cli
    driver._send_config = send_config
    with pytest.raises(CommandValidationError):
        await driver.create_traffic_profile("P10M", "download", 0)
    with pytest.raises(CommandValidationError):
        await driver.create_traffic_profile("P10M", "download", 63)
    result = await driver.create_traffic_profile("P10M", "download", 64)
    assert result.success is True


@pytest.mark.asyncio
async def test_pon_oper_states_fallback_ifdescr_saat_pemetaan_kosong():
    driver = object.__new__(drv.ZteC320Driver)

    class _Snmp:
        async def bulkwalk(self, oid):
            if oid == drv.OID_IF_NAME:
                return [("1.3.6.1.2.1.31.1.1.1.1.7", "eth0")]
            if oid == drv.OID_IF_DESCR:
                return [("1.3.6.1.2.1.2.2.1.2.7", "gpon-olt_1/2/1")]
            return [("1.3.6.1.2.1.2.2.1.8.7", "1")]

    driver._snmp = _Snmp()
    assert await driver.fetch_pon_oper_states() == {(2, 1): "up"}


@pytest.mark.asyncio
async def test_fetch_inventory_sesi_baru_sesudah_timeout_pon():
    from contextlib import asynccontextmanager

    from app.core.exceptions import DriverError as _DriverError

    driver = object.__new__(drv.ZteC320Driver)
    state_out = (
        "1/6/1:7 enable disable DyingGasp 1(GPON)\n"
        "1/6/2:8 enable disable Working 1(GPON)\n"
    )

    # Inventaris paralel (8546b29) membuka sesi terpisah per cabang
    # dan per pekerja baseinfo, jadi fake sesi tidak lagi berurutan
    # dua sesi: tiap sesi menjawab per perintah, baseinfo PON 1
    # selalu timeout (sesi beracun -> sesi baru + coba sekali lagi,
    # tetap gagal), PON 2 ter-resolve di sesi mana pun.
    class _Cli:
        async def show(self, command, read_timeout=60):
            if "onu state" in command:
                return state_out
            if "vlan summary" in command:
                return "100"
            if "running-config" in command:
                # Konfigurasi utuh minimal: running-config sah
                # berakhir terminator "end" (putaran 131 D3
                # menolak bacaan tanpa terminator sebagai
                # terpotong); isi stanza tidak relevan di tes ini.
                return "end\n"
            if "baseinfo gpon-olt_1/6/1" in command:
                raise _DriverError("timeout PON pertama")
            return "gpon-onu_1/6/2:8 HG8145V5 sn SN:HWTC2FB2BAB2 ready"

    @asynccontextmanager
    async def fake_cli():
        yield _Cli()

    driver._open_cli = fake_cli
    inventory = await driver.fetch_inventory()
    assert [o.serial_number for o in inventory.onus] == ["HWTC2FB2BAB2"]
    assert inventory.state_unresolved == 1


def test_parser_ip_host_kedua_bentuk():
    assert onu_report.parse_ip_host_value(
        "ip 10.0.0.72 mask 255.255.255.0 gateway 10.0.0.1") == {
        "mode": "static", "ip": "10.0.0.72", "mask": "255.255.255.0",
        "gateway": "10.0.0.1", "dns": None}
    parsed = onu_report.parse_ip_host_value("ip-address 10.0.0.72/24")
    assert parsed["mode"] == "static"
    assert parsed["ip"] == "10.0.0.72"
    assert parsed["mask"] == "255.255.255.0"
    body = (
        "gemport 2 flow 2\n"
        "flow 2 pri 2 vlan 100\n"
        "ip-host 2 ip 10.0.0.72 mask 255.255.255.0 gateway 10.0.0.1\n"
    )
    assert onu_report.parse_management_ip(body) == [
        (100, "static", "10.0.0.72", "255.255.255.0", "10.0.0.1", None)]


def test_builder_mgmt_ip_static_tanpa_gateway_ditolak():
    with pytest.raises(CommandValidationError):
        build_mgmt_ip_host(1, 1, 5, mode="static", vlan=100,
                           ip="10.0.0.72", netmask="255.255.255.0",
                           profile="P")
    with pytest.raises(CommandValidationError):
        build_mgmt_ip_host_upsert(
            1, 1, 5, mode="static", vlan=100, ip="10.0.0.72",
            netmask="255.255.255.0", profile="P",
            iface_state={}, mng_state={})


def test_derive_pppoe_pasangan_utuh_dan_broadcast_ditolak():
    from app.core.security import decrypt_secret, encrypt_secret

    assert tr069_service._as_wan_ip("255.255.255.255") is None
    onu = SimpleNamespace(
        onu_mode=None, wan_mode=None, pppoe_username="lama",
        wan_ip_address=None, wan_vlan=None, ip_address=None,
        mgmt_ip_mode=None, pppoe_password_enc=encrypt_secret("pass-lama"))
    changed = tr069_service.apply_derived_wan(onu, {
        "wan_mode": "pppoe", "pppoe_username": None,
        "pppoe_password": "pass-baru"})
    assert decrypt_secret(onu.pppoe_password_enc) == "pass-lama"
    changed = tr069_service.apply_derived_wan(onu, {
        "wan_mode": "pppoe", "pppoe_username": "baru",
        "pppoe_password": "pass-baru"})
    assert changed is True
    assert onu.pppoe_username == "baru"
    assert decrypt_secret(onu.pppoe_password_enc) == "pass-baru"
    # Pasangan yang sama persis tidak ditulis ulang: dekripsi
    # pembanding harus benar-benar jalan (impor decrypt_secret
    # sebelumnya hilang dan NameError-nya tertelan except).
    changed = tr069_service.apply_derived_wan(onu, {
        "wan_mode": "pppoe", "pppoe_username": "baru",
        "pppoe_password": "pass-baru"})
    assert changed is False
