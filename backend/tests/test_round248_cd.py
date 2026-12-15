"""Putaran 248 (C job/worker + D integrasi device).

C248-1: pengetatan sinyal zombie JobTimeoutError (sisa putaran
245). Batas keras worker selalu mencatat error_code
JobTimeoutError + lantai retry 180 detik, walau sesi CLI handler
sudah disconnect tuntas dan thread transport-nya terbukti
berakhir (macet non-transport sesudah sesi bersih, mis. stall DB
di fase tulis balik). Penulis berikutnya ditahan 180 detik tanpa
bukti thread masih hidup. JobTimeoutError tidak membawa sinyal
disconnect karena pembatalan batas keras mengganti
CancelledError terfinalisasi transport menjadi galat baru di
_execute_with_heartbeat.

Perbaikan: registrasi transport per eksekusi (contextvar).
Transport mendaftar saat connect(); disconnect() memfinalisasi
disconnect_incomplete seperti putaran 245. Worker membaca
registrasi sesudah batas keras: JobTimeoutError hanya berstatus
zombie (lantai retry + error_code JobTimeoutError sebagai bukti
jendela klaim) bila ada transport yang disconnect-nya tidak
tuntas, atau tidak ada bukti transport sama sekali
(konservatif). Semua transport tuntas berarti thread terbukti
berakhir: lantai retry tidak berlaku dan error_code dicatat
JobTimeoutCleanError supaya predikat jendela zombie klaim dan
probe tulis langsung tidak menahan penulis berikutnya.

C248-2: cap zombie jalur sinkron untuk timeout mentah
(run_action) dan probe community diketatkan dengan bukti yang
sama: timeout mentah yang transport-nya terbukti tuntas tidak
dicap; probe community yang gagal timeout mentah kini dicap
bila zombie belum terbukti tuntas (sebelumnya timeout mentah
probe tidak pernah dicap). Jalur klaim-berpindah _fail juga
mencap JobTimeoutError yang zombie-nya belum tuntas: bentuk
lama hanya menilai session_poisoned sehingga JobTimeoutError
pada klaim berpindah tidak meninggalkan bukti zombie apa pun
(tidak ada mark_failed, tidak ada cap).
"""

import asyncio
import threading
from types import SimpleNamespace

import pytest

from app.core.exceptions import JobTimeoutError
from app.drivers.transport import ssh as ssh_module
from app.drivers.transport.ssh import SshTransport
from app.worker import main as worker_main


class _FakeConn:
    """Koneksi netmiko palsu pola putaran 245: perintah menggantung
    sampai dilepas; disconnect bisa melepasnya atau ikut
    menggantung."""

    def __init__(self, disconnect_releases: bool = True):
        self.release = threading.Event()
        self.disconnect_releases = disconnect_releases

    def send_command_timing(self, _command, **_kwargs):
        self.release.wait(timeout=30)
        raise ConnectionResetError("socket tertutup")

    def disconnect(self):
        if self.disconnect_releases:
            self.release.set()
        else:
            self.release.wait(timeout=30)


def _transport(monkeypatch, conn: _FakeConn) -> SshTransport:
    monkeypatch.setattr(ssh_module, "ConnectHandler", lambda **_kw: conn)
    return SshTransport(host="10.0.0.1", username="a", password="b")


# --- C248-1: registrasi transport + finalisasi JobTimeoutError ------------


@pytest.mark.asyncio
async def test_batas_keras_disconnect_tuntas_tanpa_zombie(monkeypatch):
    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 2.0)
    monkeypatch.setattr(worker_main, "JOB_TIMEOUT_S", 0.2)
    conn = _FakeConn(disconnect_releases=True)
    transport = _transport(monkeypatch, conn)

    async def execute(_db, _job, _olt, _token):
        async with transport:
            await transport.send_command("show card", timeout_s=60)

    monkeypatch.setattr(worker_main, "_execute", execute)
    with pytest.raises(JobTimeoutError) as caught:
        await worker_main._execute_with_heartbeat(
            None, SimpleNamespace(id=1), None, heartbeat=False)
    exc = caught.value
    # Disconnect menutup socket dan thread perintah berakhir di
    # dalam batas selama pembatalan batas keras: tidak ada zombie.
    assert exc.disconnect_incomplete is False
    assert worker_main._zombie_unresolved(exc) is False
    assert worker_main._retry_floor(exc, "authorize_onu") is None
    assert worker_main._error_code_for(exc) == "JobTimeoutCleanError"


@pytest.mark.asyncio
async def test_batas_keras_disconnect_tidak_tuntas_tetap_zombie(monkeypatch):
    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 0.2)
    monkeypatch.setattr(worker_main, "JOB_TIMEOUT_S", 0.2)
    conn = _FakeConn(disconnect_releases=False)
    transport = _transport(monkeypatch, conn)

    async def execute(_db, _job, _olt, _token):
        async with transport:
            await transport.send_command("show card", timeout_s=60)

    monkeypatch.setattr(worker_main, "_execute", execute)
    with pytest.raises(JobTimeoutError) as caught:
        await worker_main._execute_with_heartbeat(
            None, SimpleNamespace(id=1), None, heartbeat=False)
    exc = caught.value
    # Thread perintah masih hidup sesudah batas disconnect:
    # zombie sungguhan, lantai retry + bukti jendela klaim berlaku.
    assert exc.disconnect_incomplete is True
    assert worker_main._zombie_unresolved(exc) is True
    assert worker_main._retry_floor(exc, "authorize_onu") == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    assert worker_main._error_code_for(exc) == "JobTimeoutError"
    conn.release.set()


@pytest.mark.asyncio
async def test_batas_keras_tanpa_transport_tetap_konservatif(monkeypatch):
    monkeypatch.setattr(worker_main, "JOB_TIMEOUT_S", 0.1)

    async def execute(_db, _job, _olt, _token):
        await asyncio.sleep(10)

    monkeypatch.setattr(worker_main, "_execute", execute)
    with pytest.raises(JobTimeoutError) as caught:
        await worker_main._execute_with_heartbeat(
            None, SimpleNamespace(id=1), None, heartbeat=False)
    exc = caught.value
    # Tanpa bukti transport tidak ada bukti thread berakhir:
    # perilaku lama dipertahankan.
    assert exc.disconnect_incomplete is True
    assert worker_main._retry_floor(exc, "authorize_onu") == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    assert worker_main._error_code_for(exc) == "JobTimeoutError"


def test_job_timeout_bawaan_konservatif():
    exc = JobTimeoutError("x")
    assert exc.disconnect_incomplete is True
    assert worker_main._zombie_unresolved(exc) is True
    assert worker_main._retry_floor(exc) == \
        worker_main.JOB_TIMEOUT_RETRY_FLOOR
    assert worker_main._error_code_for(exc) == "JobTimeoutError"
    exc.disconnect_incomplete = False
    assert worker_main._zombie_unresolved(exc) is False
    assert worker_main._retry_floor(exc) is None
    assert worker_main._error_code_for(exc) == "JobTimeoutCleanError"


@pytest.mark.asyncio
async def test_connect_gagal_tuntas_memfinalisasi_bersih(monkeypatch):
    def refused(**_kwargs):
        raise ConnectionRefusedError("ditolak")

    monkeypatch.setattr(ssh_module, "ConnectHandler", refused)
    transport = SshTransport(host="10.0.0.1", username="a", password="b")
    from app.core.exceptions import SessionRefusedError

    with pytest.raises(SessionRefusedError):
        await transport.connect()
    # ConnectHandler selesai dengan galat: tidak ada sesi dan
    # tidak ada thread yang bisa menjadi zombie.
    assert transport.disconnect_incomplete is False


# --- C248-1: pencatatan kegagalan memakai kode + lantai yang diketatkan ---


class _FakeOlt:
    host = "192.0.2.1"
    cli_port = 22
    snmp_port = 161
    status = "online"
    last_error = None


class _FailDb:
    def __init__(self, job):
        self._job = job

    async def rollback(self):
        pass

    async def get(self, model, _pk, populate_existing=False):
        from app.models.job import Job

        if model is Job:
            return self._job
        return _FakeOlt()

    async def execute(self, _stmt):
        # Cap zombie membaca host/cli_port/snmp_port saja (586).
        return SimpleNamespace(
            first=lambda: ("192.0.2.1", 22, 161))


def _running_job():
    return SimpleNamespace(
        id=1, job_type="authorize_onu", status="running",
        started_at="token-1", attempts=1, max_attempts=3,
        olt_id=7, onu_id=None, created_by=None)


@pytest.mark.asyncio
async def test_fail_job_timeout_bersih_tanpa_lantai_dan_kode_bersih(
        monkeypatch):
    captured = {}

    async def fake_mark_failed(_db, _job, _message, code, started_at=None,
                               min_delay=None, mark_onu_divergence=False):
        captured["code"] = code
        captured["min_delay"] = min_delay
        return True

    monkeypatch.setattr(worker_main.job_repo, "mark_failed", fake_mark_failed)
    exc = JobTimeoutError("batas")
    exc.disconnect_incomplete = False
    await worker_main._fail(
        _FailDb(_running_job()), 1, exc, claim_token="token-1")
    assert captured == {"code": "JobTimeoutCleanError", "min_delay": None}


@pytest.mark.asyncio
async def test_fail_job_timeout_zombie_lantai_dan_kode_zombie(monkeypatch):
    captured = {}
    stamped: list[str] = []

    async def fake_mark_failed(_db, _job, _message, code, started_at=None,
                               min_delay=None, mark_onu_divergence=False):
        captured["code"] = code
        captured["min_delay"] = min_delay
        return True

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main.job_repo, "mark_failed", fake_mark_failed)
    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    await worker_main._fail(
        _FailDb(_running_job()), 1, JobTimeoutError("batas"),
        claim_token="token-1")
    assert captured == {
        "code": "JobTimeoutError",
        "min_delay": worker_main.JOB_TIMEOUT_RETRY_FLOOR}
    # Cap per device ikut dicatat sebagai bukti zombie yang sama.
    assert stamped != []


@pytest.mark.asyncio
async def test_fail_klaim_berpindah_job_timeout_zombie_mencap(monkeypatch):
    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    job = _running_job()
    job.started_at = "token-baru"
    await worker_main._fail(
        _FailDb(job), 1, JobTimeoutError("batas"), claim_token="token-1")
    # Klaim berpindah: tidak ada mark_failed yang menulis bukti
    # JobTimeoutError, jadi cap adalah satu-satunya bukti zombie
    # bagi penulis berikutnya.
    assert stamped != []


@pytest.mark.asyncio
async def test_fail_klaim_berpindah_job_timeout_bersih_tanpa_cap(
        monkeypatch):
    stamped: list[str] = []

    async def fake_stamp(dkey: str) -> None:
        stamped.append(dkey)

    monkeypatch.setattr(worker_main, "stamp_cli_write_zombie", fake_stamp)
    job = _running_job()
    job.started_at = "token-baru"
    exc = JobTimeoutError("batas")
    exc.disconnect_incomplete = False
    await worker_main._fail(
        _FailDb(job), 1, exc, claim_token="token-1")
    assert stamped == []


# --- C248-2: bukti bersih registrasi untuk jalur sinkron -------------------


@pytest.mark.asyncio
async def test_registrasi_bukti_bersih_jalur_sinkron(monkeypatch):
    from app.drivers.transport import registry

    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 2.0)
    registry.ensure_transport_tracking()
    # Belum ada transport: belum terbukti bersih.
    assert registry.zombie_proven_clean(TimeoutError()) is False
    conn = _FakeConn(disconnect_releases=True)
    transport = _transport(monkeypatch, conn)
    async with transport:
        with pytest.raises(Exception):
            await transport.send_command("show card", timeout_s=0.1)
    # Disconnect tuntas: timeout mentah sesudahnya tidak perlu cap.
    assert registry.zombie_proven_clean(TimeoutError()) is True
    # Galat ber-atribut final False juga bukti bersih tanpa
    # registrasi yang membantah.
    clean = TimeoutError()
    clean.disconnect_incomplete = False
    assert registry.zombie_proven_clean(clean) is True


@pytest.mark.asyncio
async def test_registrasi_satu_zombie_membatalkan_bukti_bersih(monkeypatch):
    from app.drivers.transport import registry

    monkeypatch.setattr(ssh_module, "DISCONNECT_TIMEOUT_S", 0.2)
    registry.ensure_transport_tracking()
    conn = _FakeConn(disconnect_releases=False)
    transport = _transport(monkeypatch, conn)
    async with transport:
        with pytest.raises(Exception):
            await transport.send_command("show card", timeout_s=0.1)
    # Satu transport zombie cukup: bukti bersih gugur walau galat
    # lain ber-atribut False.
    clean = TimeoutError()
    clean.disconnect_incomplete = False
    assert registry.zombie_proven_clean(clean) is False
    assert registry.zombie_proven_clean(TimeoutError()) is False
    conn.release.set()
    await transport.disconnect()
