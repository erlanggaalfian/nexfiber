"""Putaran 143 area C (job/worker) dan D (integrasi device).

C143-1: _execute_with_heartbeat memakai asyncio.wait_for lalu
menangkap TimeoutError: TimeoutError yang diangkat handler sendiri
(pool DB timeout, wait_for dalam handler yang is not terbungkus
transport) cannot be dibedakan dari timeout batas keras, sehingga
kegagalan handler on-minute time limit kedua tercatat "dihentikan batas
waktu 30-minute time limit" dan mendapat lantai retry batas keras padahal
batasnya is not pernah tercapai.

C143-2: claim_next mengklaim job pending apa adanya. Baris
warisan/suntingan manual ber-attempts >= max_attempts (atau kelas
sekali-percobaan ber-attempts >= 1 dengan max_attempts warisan > 1)
dijalankan melewati anggarannya; for reboot/reset itu berarti
perintah yang bisa sudah terkirim dijalankan kedua kalinya.
Invarian kelas yang ditegakkan enqueue, jalur gagal, shutdown, dan
stale-release (putaran 110/122/140) masih bolong di titik klaim.

C143-3: mark_failed menulis error_code apa adanya ke kolom
String(50) dan mengiris error_message[:1000] tanpa penjaga tipe:
kode lebih panjang meledak DataError di flush penanda akhir
(jalur utama dan cadangan sama-sama gagal, job tertinggal running
sampai stale-release menutupnya WorkerDied), pesan non-teks
meledak TypeError dengan akibat yang sama. requeue_unpenalized
juga menerima delay negatif/raksasa apa adanya (run_after lampau
atau OverflowError penjumlahan datetime).

C143-4: save_config_due membandingkan cap sukses terakhir dengan
datetime berzona tanpa normalisasi: cap naif (baris warisan)
meledak TypeError di luar try per-OLT enqueue_for_active_olts dan
membatalkan seluruh tick save_olt_config, not only OLT itu.
Pola normalisasi naif-ke-UTC is already in use tenggat penundaan
worker; scheduler belum.

D143-1: _parse_host_ip memilih IP menurut urutan kemunculan blok
Host ID di laporan ip-host, padahal aturan DECISIONS.md adalah
urutan Host ID (pertama yang not 0.0.0.0). Laporan yang bloknya
tidak urut memilih IP Host 2 padahal Host 1 juga sah sekelas,
sehingga chip Setup WAN/Mgmt IP menunjuk alamat host yang salah.

D143-2: titik masuk driver ZTE membangun nama interface dari
slot/port/onu_id tanpa validasi posisi: Value mustahil dari baris
DB korup/warisan or payload lama (slot 0, onu_id 999, bool,
float, teks) terinterpolasi menjadi perintah CLI karangan yang
ditolak device dengan sebab generik, or meledak TypeError di
perbandingan batas, padahal Value sah lain di titik yang sama
(VLAN, profil, IP) dijaga validator za.* dan dijawab 422.

D143-3: timeout transport CLI dan GenieACS is not divalidasi:
timeout_s=None berarti wait_for tanpa batas (pembacaan netmiko
menggantung, heartbeat menahan stale-release), NaN/inf meledak di
penjadwalan wait_for after task thread created (thread berjalan
di sesi yang is not diracuni), dan timeout NBI negatif/NaN meledak
ValueError konstruksi httpx.Timeout yang not HTTPError sehingga
tercatat kesalahan internal permanen.
"""

import asyncio
import math
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import delete, select, text, update

from app.core.db import SessionLocal, engine
from app.core.exceptions import DriverError, JobTimeoutError
from app.drivers.errors import CommandValidationError
from app.drivers import onu_report
from app.drivers import zte_onu_actions as za
from app.drivers.transport.ssh import SshTransport
from app.models.activity_log import ActivityLog
from app.models.job import Job
from app.models.olt import Olt, PonPort
from app.models.onu import Onu
from app.models.user import User
from app.repositories import job_repo
from app.services.genieacs_service import AcsError, GenieAcsClient
from app.worker import main as worker


# --- C143-1: timeout handler bukan batas keras ------------------------------

@pytest.mark.asyncio
async def test_timeout_handler_tidak_disamarkan_batas_keras(monkeypatch):
    async def _raise_timeout(db, job, olt, claim_token=None):
        raise TimeoutError("pool basis data timeout")

    monkeypatch.setattr(worker, "_execute", _raise_timeout)
    job = SimpleNamespace(id=1431)
    with pytest.raises(TimeoutError) as excinfo:
        await worker._execute_with_heartbeat(
            None, job, None, heartbeat=False)
    assert type(excinfo.value) is TimeoutError
    assert not isinstance(excinfo.value, JobTimeoutError)


@pytest.mark.asyncio
async def test_batas_keras_tetap_job_timeout(monkeypatch):
    async def _sleep(db, job, olt, claim_token=None):
        await asyncio.sleep(30)

    monkeypatch.setattr(worker, "_execute", _sleep)
    monkeypatch.setattr(worker, "JOB_TIMEOUT_S", 0.05)
    job = SimpleNamespace(id=1432)
    with pytest.raises(JobTimeoutError):
        await worker._execute_with_heartbeat(
            None, job, None, heartbeat=False)


# --- C143-2: klaim tidak menjalankan job beranggaran habis -------------------

async def _require_db():
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception:
        pytest.skip("Postgres is not terjangkau")


@pytest.mark.asyncio
async def test_klaim_menutup_pending_beranggaran_habis_db():
    await _require_db()
    tag = uuid.uuid4().hex[:8]
    now = datetime.now(UTC)
    user_id = None
    olt_ids: list[int] = []
    pon_ids: list[int] = []
    onu_ids: list[int] = []
    job_ids: list[int] = []
    deferred: list[tuple[int, datetime]] = []
    try:
        async with SessionLocal() as db:
            user = User(username=f"r143_{tag}", full_name=tag,
                        password_hash="x", role="admin")
            db.add(user)
            await db.flush()
            user_id = user.id
            base_port = 20000 + (int(tag[:4], 16) % 20000)
            olt = Olt(
                name=f"r143{tag}", host="192.0.2.143", vendor="zte",
                model="C320", cli_username="x", cli_password_enc=b"x",
                snmp_community_enc=b"x", owner_id=user_id,
                pon_port_count=16, cli_port=base_port, snmp_port=None,
                is_active=True)
            db.add(olt)
            await db.flush()
            olt_ids = [olt.id]
            pon = PonPort(olt_id=olt.id, slot=1, port=1)
            db.add(pon)
            await db.flush()
            pon_ids = [pon.id]
            onu = Onu(
                olt_id=olt.id, pon_port_id=pon.id, onu_index=7,
                serial_number=f"HWTC{tag.upper()}",
                config_state="success",
                last_sync_at=now - timedelta(hours=1))
            db.add(onu)
            await db.flush()
            onu_ids = [onu.id]

            def make_job(job_type, attempts, max_attempts, onu_id=None):
                return Job(
                    job_type=job_type, status="pending", olt_id=olt.id,
                    onu_id=onu_id, payload={}, attempts=attempts,
                    max_attempts=max_attempts,
                    run_after=now - timedelta(minutes=1))

            # Reboot warisan: sudah pernah dicoba, max_attempts 3.
            reboot = make_job("reboot_onu", 1, 3, onu.id)
            # Job tulis biasa yang anggarannya habis persis.
            write = make_job("set_state", 3, 3, onu.id)
            # Job sehat: masih punya anggaran, inilah yang diklaim.
            healthy = make_job("resync_onu", 1, 3, onu.id)
            db.add_all([reboot, write, healthy])
            await db.commit()
            job_ids = [reboot.id, write.id, healthy.id]
            reboot_id, write_id, healthy_id = reboot.id, write.id, healthy.id

        # Isolasi klaim global (pola r104): tunda job asing siap klaim.
        async with SessionLocal() as db:
            rows = (await db.execute(
                select(Job.id, Job.run_after).where(
                    Job.status == "pending",
                    Job.run_after <= now,
                    Job.id.notin_(job_ids)))).all()
            deferred = [(r.id, r.run_after) for r in rows]
            if deferred:
                await db.execute(
                    update(Job)
                    .where(Job.id.in_([d[0] for d in deferred]))
                    .values(run_after=now + timedelta(days=1)))
                await db.commit()

        async with SessionLocal() as db:
            claimed = await job_repo.claim_next(db, "r143-test")
            await db.commit()
            assert claimed is not None
            assert claimed.id == healthy_id
            assert claimed.attempts == 2

        async with SessionLocal() as db:
            rows = {j.id: j for j in (await db.execute(
                select(Job).where(Job.id.in_([reboot_id, write_id])))).scalars()}
            for job in rows.values():
                assert job.status == "failed"
                assert job.error_code == "AttemptsExhausted"
                assert job.finished_at is not None
            # Penanda divergensi job tulis yang habis: baris ONU
            # belum terverifikasi (last_sync_at kosong) seperti
            # stale-release, bukan tetap success ber-cap lama.
            onu = await db.get(Onu, onu_ids[0])
            assert onu.last_sync_at is None
    finally:
        async with SessionLocal() as db:
            for jid, run_after in deferred:
                await db.execute(
                    update(Job).where(Job.id == jid)
                    .values(run_after=run_after))
            if job_ids:
                await db.execute(
                    delete(ActivityLog).where(
                        ActivityLog.job_id.in_(job_ids)))
                await db.execute(
                    delete(Job).where(Job.id.in_(job_ids)))
            if onu_ids:
                await db.execute(
                    delete(Onu).where(Onu.id.in_(onu_ids)))
            if pon_ids:
                await db.execute(
                    delete(PonPort).where(PonPort.id.in_(pon_ids)))
            if olt_ids:
                await db.execute(
                    delete(Olt).where(Olt.id.in_(olt_ids)))
            if user_id:
                await db.execute(
                    delete(User).where(User.id == user_id))
            await db.commit()


# --- C143-3: penanda akhir tahan bentuk masukan ------------------------------

def test_bounded_error_text_menjepit_kode_dan_pesan():
    message, code = job_repo._bounded_error_text("x" * 2000, "E" * 80)
    assert len(message) == 1000
    assert code == "E" * 50
    message, code = job_repo._bounded_error_text(None, "")
    assert message == ""
    assert code is None


class _MarkDb:
    """Sesi palsu penanda akhir: UPDATE diterapkan ke objek job."""

    def __init__(self, job):
        self._job = job
        self.values = None

    async def execute(self, stmt):
        self.values = stmt.compile().params
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass

    async def refresh(self, _job):
        pass

    async def flush(self):
        pass


@pytest.mark.asyncio
async def test_mark_failed_kode_kepanjangan_tidak_meledak():
    job = SimpleNamespace(
        id=1433, job_type="resync_onu", status="running",
        attempts=3, max_attempts=3, onu_id=None,
        started_at=datetime.now(UTC))
    db = _MarkDb(job)
    ok = await job_repo.mark_failed(db, job, None, "K" * 80)
    assert ok is True
    assert job.status == "failed"
    assert job.error_code == "K" * 50
    assert job.error_message == ""


@pytest.mark.asyncio
async def test_requeue_delay_raksasa_dijepit():
    job = SimpleNamespace(
        id=1434, job_type="resync_onu", status="running",
        attempts=1, max_attempts=3, onu_id=None,
        started_at=datetime.now(UTC))
    db = _MarkDb(job)
    ok = await job_repo.requeue_unpenalized(
        db, job, timedelta(days=99999), "tunda")
    assert ok is True
    assert job.run_after <= datetime.now(UTC) + timedelta(days=1, seconds=5)


# --- C143-4: save_config_due tahan cap naif -----------------------------------

def test_save_config_due_cap_naif_dibaca_utc():
    from app.worker.schedules import save_config_due

    now = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    naive_recent = datetime(2026, 12, 7, 11, 30)
    naive_old = datetime(2026, 12, 7, 10, 0)
    assert save_config_due(naive_recent, now, 60) is False
    assert save_config_due(naive_old, now, 60) is True
    assert save_config_due(None, now, 60) is True


# --- D143-1: urutan Host ID ---------------------------------------------------

_REPORT_REORDERED = """Host ID: 2
Current IP address: 10.10.0.2
Host ID: 1
Current IP address: 10.10.0.1
"""

_RUNNING_HOSTS = """pon-onu-mng gpon-onu_1/1/1:1
  vlan-filter iphost 1 pri 0 vlan 200
  vlan-filter iphost 2 pri 0 vlan 200
"""


def test_parse_wan_ip_mengikuti_urutan_host_id():
    # Kedua host non-management: Host 1 menang walau bloknya
    # muncul sesudah Host 2 di laporan.
    assert onu_report.parse_wan_ip(
        _REPORT_REORDERED, _RUNNING_HOSTS, {100}) == "10.10.0.1"


def test_parse_current_ip_mengikuti_urutan_host_id():
    running = _RUNNING_HOSTS.replace("vlan 200", "vlan 100")
    assert onu_report.parse_current_ip(
        _REPORT_REORDERED, running, {100}) == "10.10.0.1"


# --- IP WAN tanpa tanda management di master (ONU 7000 GBB) ------------------

_REPORT_PPPOE = """Host ID: 1
Host name: ppp0
IP addres: 0.0.0.0
Current IP address: 172.29.97.182
Host ID: 2
Current IP address: 10.111.200.9
"""

_RUNNING_PPPOE = """pon-onu-mng gpon-onu_1/1/1:21
  vlan-filter iphost 1 pri 0 vlan 15
  vlan-filter iphost 2 pri 0 vlan 100
"""


def test_parse_wan_ip_himpunan_management_kosong_pakai_vlan_wan_onu():
    # Master GBB belum menandai VLAN management: host di VLAN
    # WAN ONU sendiri (15) adalah bukti positif kelas WAN.
    assert onu_report.parse_wan_ip(
        _REPORT_PPPOE, _RUNNING_PPPOE, set(), wan_vlan=15) == "172.29.97.182"


def test_parse_wan_ip_himpunan_kosong_tanpa_vlan_wan_tetap_none():
    assert onu_report.parse_wan_ip(
        _REPORT_PPPOE, _RUNNING_PPPOE, set()) is None


def test_parse_wan_ip_himpunan_kosong_host_vlan_lain_dilewati():
    # Host 2 (VLAN 100) bisa saja management yang belum ditandai
    # master: tanpa bukti VLAN WAN ONU ia tidak diklaim WAN.
    report = _REPORT_PPPOE.replace("172.29.97.182", "0.0.0.0")
    assert onu_report.parse_wan_ip(
        report, _RUNNING_PPPOE, set(), wan_vlan=15) is None


def test_parse_wan_ip_himpunan_terisi_perilaku_lama():
    # Master menandai 100 management: host non-management mana
    # pun tetap WAN walau bukan primary VLAN ONU.
    assert onu_report.parse_wan_ip(
        _REPORT_PPPOE, _RUNNING_PPPOE, {100}, wan_vlan=99) == "172.29.97.182"


# --- D143-2: gerbang posisi driver ---------------------------------------------

@pytest.mark.parametrize("slot,port,onu_id", [
    (0, 1, 1), (1, 0, 1), (1, 1, 0), (1, 1, 257), (65, 1, 1),
    (True, 1, 1), (1.5, 1, 1), ("1", 1, 1), (1, 1, None),
])
def test_onu_iface_menolak_posisi_mustahil(slot, port, onu_id):
    with pytest.raises(CommandValidationError):
        za.onu_iface(slot, port, onu_id)


def test_onu_iface_posisi_sah():
    assert za.onu_iface(1, 6, 7) == "gpon-onu_1/1/6:7"
    assert za.olt_iface(1, 6) == "gpon-olt_1/1/6"


def test_builder_authorize_menolak_posisi_mustahil():
    from app.drivers.types import AuthorizeRequest
    from app.drivers.zte_c320 import build_authorize_create_commands

    req = AuthorizeRequest(
        slot=0, port=1, onu_id=1, serial_number="HWTC12345678",
        auth_type="sn")
    with pytest.raises(CommandValidationError):
        build_authorize_create_commands(req)


def test_driver_posisi_per_model():
    from app.drivers.zte_c300 import ZteC300Driver

    driver = ZteC300Driver.__new__(ZteC300Driver)
    with pytest.raises(CommandValidationError):
        driver._onu_iface(33, 1, 1)  # slot C300 maksimal 32 (TGR slot 20 sah)
    assert driver._onu_iface(20, 1, 1) == "gpon-onu_1/20/1:1"


# --- D143-3: validasi timeout ---------------------------------------------------

@pytest.mark.parametrize("value", [None, True, "10", float("nan"),
                                   float("inf"), 0, -5, 99999])
def test_require_timeout_menolak_nilai_tidak_sah(value):
    from app.drivers.transport.output import require_timeout

    with pytest.raises(DriverError):
        require_timeout(value)


def test_require_timeout_nilai_sah():
    from app.drivers.transport.output import require_timeout

    assert require_timeout(30) == 30.0
    assert require_timeout(300.5) == 300.5


@pytest.mark.asyncio
async def test_transport_timeout_tidak_sah_tanpa_menyentuh_sesi():
    transport = SshTransport("192.0.2.1", "u", "p")
    transport._conn = SimpleNamespace(
        send_command_timing=lambda *a, **k: "ok")
    with pytest.raises(DriverError):
        await transport.send_command("show version", timeout_s=None)
    # Sesi tidak diracuni: validasi berjalan sebelum thread apa pun.
    assert transport._broken is False
    assert transport._conn is not None
    with pytest.raises(DriverError):
        await transport.show("show version", read_timeout=math.inf)
    assert transport._broken is False


@pytest.mark.asyncio
async def test_genieacs_timeout_tidak_sah_acs_error_sesaat():
    client = GenieAcsClient("http://127.0.0.1:7559")
    for bad in (None, float("nan"), -1, 0):
        with pytest.raises(AcsError) as excinfo:
            await client._request_status("GET", "/devices/", timeout=bad)
        assert excinfo.value.transient is True
