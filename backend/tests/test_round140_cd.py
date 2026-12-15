"""Putaran 140 area C (job/worker) dan D (integrasi device).

C140-1: invarian kelas sekali-percobaan (reboot/reset) ditegakkan di
enqueue, shutdown, dan stale-release, tetapi jalur gagal biasa
(_apply_failure_outcome) is not menegakkannya: baris warisan/suntingan
manual ber-max_attempts > 1 yang handlernya gagal (termasuk batas
keras JobTimeoutError after perintah bisa terkirim) di-retry
mark_failed dan reboot/reset berjalan dua kali.

C140-2: mark_success menyimpan result handler apa adanya ke JSONB.
Result berfloat NaN/Infinity or bertipe tak ter-serialisasi JSON
(Decimal/datetime dari bug handler) meledak di flush after handler
sukses dan tulisan device-nya teraplikasi: job tercatat gagal dan
di-retry, mengaplikasikan ulang pekerjaan yang sudah selesai.
Gerbang payload enqueue (C137-1) menolak bentuk yang sama di pintu
masuk; result is not punya gerbang setara.

C140-3: _interval scheduler memakai int() mentah: Value inf meledak
OverflowError (tidak tertangkap except TypeError/ValueError) sehingga
start_scheduler gagal dan scheduler is not pernah jalan, bool True
menjadi interval minimum, dan float pecahan terpotong diam-diam.
Pola ketat traffic_interval_minutes sudah ada; _interval belum
mengikutinya, padahal docstring-nya menjanjikan Value rusak tidak
menggagalkan start worker.

D140-1: _has_pending_task GenieACS mencocokkan nama task tanpa
memverifikasi field device barisnya: NBI/proxy rusak yang mengabaikan
query device membuat task reboot device lain terbaca "sudah terantre"
for device ini, sehingga reboot() mengaku terantre tanpa pernah
mengirim task dan add_object_once tertahan selamanya. Pasangannya
(_task_still_pending, _task_fault, get_device) sudah memverifikasi
identitas baris (D137-1).

D140-2: faults() ter-scope mempercayai query device $in NBI apa
adanya: NBI yang mengabaikan query mengembalikan fault device di
luar cakupan pengguna, dan list_faults menampilkannya (device_id,
pesan, detail) ke pengguna ter-scope itu. Saringan cakupan wajib
ditegakkan di sisi klien seperti verifikasi identitas D137-1.

D140-3: walk SNMP membaca halaman varbind kosong (dan halaman berisi
baris kosong saja) sebagai akhir walk yang sah, mengembalikan tabel
terpotong seolah utuh. Bentuk itu di luar kontrak pysnmp (akhir MIB
dijawab varbind exception EndOfMibView); get() sudah menjawabnya
DriverError sejak putaran 110, walk belum. Tabel terpotong yang
diklaim utuh menandai ONU absent dari sampel yang is not lengkap.

D140-4: error_message job disimpan dari str(AppError) tanpa redaksi,
padahal kolom itu tampil ke semua peran dalam cakupan lewat JobOut.
Pesan yang sama ditulis ke olt.last_error dengan redact_secrets
(putaran 124), tetapi permukaan tampil keduanya is not sama-sama
diredaksi: teks device/operator berbenih rahasia (mis. gema
perintah PPPoE on pesan penolakan) bertahan di error_message dan
terbaca non-manager. Redaksi wajib di titik tulis bersama
(_apply_failure_outcome) dan pertahanan jalur baca redact_job untuk
baris lama, pola yang sama dengan raw_command/raw_output.
"""

import json
import math
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import httpx
import pytest

from app.core.exceptions import CommandRejectedError, DriverError, JobTimeoutError
from app.drivers.transport import snmp as snmp_transport
from app.drivers.transport.snmp import SnmpTransport
from app.repositories import job_repo
from app.services import genieacs_service as acs
from app.services.job_service import redact_job
from app.worker import main as worker
from app.worker.schedules import _interval

# --- C140-1: invarian sekali-percobaan di jalur gagal ----------------------

class _OutcomeDb:
    async def get(self, _model, _ident, **_kw):
        return None


def _outcome_job(job_type="reboot_onu", attempts=1, max_attempts=3):
    return SimpleNamespace(
        id=77, job_type=job_type, status="running",
        attempts=attempts, max_attempts=max_attempts,
        olt_id=31, onu_id=9, created_by=None,
        started_at=datetime.now(UTC))


@pytest.mark.asyncio
async def test_single_attempt_gagal_ditutup_terminal():
    job = _outcome_job()
    await worker._apply_failure_outcome(
        _OutcomeDb(), job, DriverError("sesi CLI putus di tengah perintah"))
    assert job.attempts == job.max_attempts


@pytest.mark.asyncio
async def test_single_attempt_timeout_ditutup_terminal():
    job = _outcome_job(job_type="tr069_factory_reset")
    await worker._apply_failure_outcome(
        _OutcomeDb(), job, JobTimeoutError("Job stopped at the 30-minute time limit"))
    assert job.attempts == job.max_attempts


@pytest.mark.asyncio
async def test_job_biasa_tetap_retry():
    job = _outcome_job(job_type="resync_onu")
    await worker._apply_failure_outcome(
        _OutcomeDb(), job, DriverError("sesi CLI putus di tengah perintah"))
    assert job.attempts == 1


class _FailDb:
    """Sesi palsu _fail: UPDATE penanda diterapkan ke objek job."""

    def __init__(self, job):
        self._job = job

    async def get(self, model, _ident, **_kw):
        return self._job if model.__name__ == "Job" else None

    async def rollback(self):
        pass

    async def commit(self):
        pass

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key, getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


@pytest.mark.asyncio
async def test_fail_reboot_warisan_tidak_retry():
    job = _outcome_job()
    await worker._fail(
        _FailDb(job), job.id, DriverError("sesi CLI putus"), job.started_at)
    assert job.status == "failed"
    assert job.attempts == 3


# --- C140-2: result handler wajib aman JSONB -------------------------------

class _MarkDb:
    def __init__(self):
        self.values = {}

    async def execute(self, stmt, *_a, **_kw):
        for column, value in stmt._values.items():
            self.values[column.key] = getattr(value, "value", value)
        return SimpleNamespace(rowcount=1)

    async def commit(self):
        pass

    async def rollback(self):
        pass


def _mark_job():
    return SimpleNamespace(
        id=5, status="running", started_at=datetime.now(UTC),
        attempts=1, result=None, finished_at=None, duration_ms=None,
        error_message="lama", error_code="Lama", locked_at=None,
        locked_by=None)


@pytest.mark.asyncio
async def test_mark_success_result_non_finite_disanitasi():
    db = _MarkDb()
    job = _mark_job()
    ok = await job_repo.mark_success(db, job, {
        "rx": math.nan, "nested": {"inf": math.inf}, "ok": 1.5})
    assert ok is True
    stored = db.values["result"]
    json.dumps(stored, allow_nan=False)  # tidak boleh meledak
    assert stored["rx"] is None
    assert stored["nested"]["inf"] is None
    assert stored["ok"] == 1.5


@pytest.mark.asyncio
async def test_mark_success_result_tipe_lain_disanitasi():
    db = _MarkDb()
    job = _mark_job()
    when = datetime(2026, 12, 7, 18, 30, tzinfo=UTC)
    ok = await job_repo.mark_success(db, job, {
        "dec": Decimal("2.5"), "when": when,
        "lst": [Decimal("1")], "name": "selesai"})
    assert ok is True
    stored = db.values["result"]
    json.dumps(stored, allow_nan=False)
    assert stored["dec"] == 2.5
    assert stored["when"] == when.isoformat()
    assert stored["lst"] == [1.0]
    assert stored["name"] == "selesai"


@pytest.mark.asyncio
async def test_mark_success_result_bersih_tidak_berubah():
    db = _MarkDb()
    job = _mark_job()
    result = {"updated": 3, "message": "ok", "items": [1, "a", None]}
    assert await job_repo.mark_success(db, job, result) is True
    assert db.values["result"] == result


# --- C140-3: interval scheduler ketat --------------------------------------

def test_interval_inf_jatuh_ke_default():
    assert _interval({"k": math.inf}, "k", 60, 30, 3600) == 60


def test_interval_bool_jatuh_ke_default():
    assert _interval({"k": True}, "k", 60, 30, 3600) == 60


def test_interval_float_pecahan_jatuh_ke_default():
    assert _interval({"k": 61.9}, "k", 60, 30, 3600) == 60


def test_interval_sah_tetap_bekerja():
    assert _interval({"k": 45}, "k", 60, 30, 3600) == 45
    assert _interval({"k": "45"}, "k", 60, 30, 3600) == 45
    assert _interval({"k": 45.0}, "k", 60, 30, 3600) == 45
    assert _interval({"k": 10}, "k", 60, 30, 3600) == 30
    assert _interval({"k": 99999}, "k", 60, 30, 3600) == 3600
    assert _interval({}, "k", 60, 30, 3600) == 60
    assert _interval({"k": None}, "k", 60, 30, 3600) == 60
    assert _interval({"k": "rusak"}, "k", 60, 30, 3600) == 60


# --- D140-1: task pending wajib milik device ini ---------------------------

def _client(handler) -> acs.GenieAcsClient:
    return acs.GenieAcsClient(
        "http://127.0.0.1:7559", transport=httpx.MockTransport(handler))


def _tasks_handler(tasks, posts=None):
    def handler(request):
        if request.method == "POST":
            if posts is not None:
                posts.append(request.url.path)
            return httpx.Response(202, json={
                "_id": "t1", "name": "reboot", "device": "dev1"})
        return httpx.Response(200, json=list(tasks))

    return handler


@pytest.mark.asyncio
async def test_task_pending_device_lain_bukan_bukti():
    handler = _tasks_handler([
        {"_id": "t9", "name": "reboot", "device": "OTHER"}])
    with pytest.raises(acs.AcsError) as excinfo:
        await _client(handler)._has_pending_task("dev1", "reboot")
    assert excinfo.value.transient is True


@pytest.mark.asyncio
async def test_task_pending_campuran_dinilai_dari_device_ini():
    handler = _tasks_handler([
        {"_id": "t9", "name": "reboot", "device": "OTHER"},
        {"_id": "t2", "name": "setParameterValues", "device": "dev1"}])
    assert await _client(handler)._has_pending_task("dev1", "reboot") is False


@pytest.mark.asyncio
async def test_task_pending_device_ini_tetap_true():
    handler = _tasks_handler([
        {"_id": "t2", "name": "reboot", "device": "dev1"}])
    assert await _client(handler)._has_pending_task("dev1", "reboot") is True


@pytest.mark.asyncio
async def test_task_pending_kosong_tetap_false():
    assert await _client(_tasks_handler([]))._has_pending_task(
        "dev1", "reboot") is False


@pytest.mark.asyncio
async def test_reboot_tidak_mengaku_terantre_dari_task_device_lain():
    posts = []
    handler = _tasks_handler([
        {"_id": "t9", "name": "reboot", "device": "OTHER"}], posts=posts)
    with pytest.raises(acs.AcsError):
        await _client(handler).reboot("dev1")
    assert posts == []


# --- D140-2: fault ter-scope disaring di klien -----------------------------

def _faults_handler(faults):
    def handler(request):
        return httpx.Response(200, json=list(faults))

    return handler


@pytest.mark.asyncio
async def test_faults_ter_scope_menyaring_device_luar():
    handler = _faults_handler([
        {"_id": "f1", "device": "dev1", "code": "9007"},
        {"_id": "f2", "device": "OTHER", "code": "9007"}])
    out = await _client(handler).faults(50, device_ids={"dev1"})
    assert [f["_id"] for f in out] == ["f1"]


@pytest.mark.asyncio
async def test_faults_tanpa_scope_tetap_semua():
    handler = _faults_handler([
        {"_id": "f1", "device": "dev1"}, {"_id": "f2", "device": "OTHER"}])
    out = await _client(handler).faults(50)
    assert [f["_id"] for f in out] == ["f1", "f2"]


# --- D140-3: halaman walk kosong bukan akhir sah ---------------------------

BASE = "1.3.6.1.2.1.31.1.1.1.1"


class _PagedBulkCmd:
    def __init__(self, pages):
        self.pages = pages
        self.calls = 0

    async def __call__(self, engine, auth, target, ctx, non_repeaters,
                       max_reps, obj, lexicographicMode=False):
        page = self.pages[min(self.calls, len(self.pages) - 1)]
        self.calls += 1
        return None, None, 0, page


@pytest.mark.asyncio
async def test_bulkwalk_halaman_kosong_gagal_jujur(monkeypatch):
    monkeypatch.setattr(snmp_transport, "bulkCmd", _PagedBulkCmd([[]]))
    with pytest.raises(DriverError, match="empty"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)


@pytest.mark.asyncio
async def test_bulkwalk_kosong_di_tengah_gagal_jujur(monkeypatch):
    fake = _PagedBulkCmd([
        [[(f"{BASE}.1", "a")], [(f"{BASE}.2", "b")]],
        [],
    ])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    with pytest.raises(DriverError, match="empty"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)


@pytest.mark.asyncio
async def test_bulkwalk_baris_kosong_gagal_jujur(monkeypatch):
    monkeypatch.setattr(snmp_transport, "bulkCmd", _PagedBulkCmd([[[]]]))
    with pytest.raises(DriverError, match="empty"):
        await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)


class EndOfMibView:
    pass


@pytest.mark.asyncio
async def test_bulkwalk_exception_varbind_tetap_akhir_sah(monkeypatch):
    fake = _PagedBulkCmd([
        [[(f"{BASE}.1", "a")], [(f"{BASE}.1", EndOfMibView())]],
    ])
    monkeypatch.setattr(snmp_transport, "bulkCmd", fake)
    rows = await SnmpTransport("192.0.2.1", "c").bulkwalk(BASE)
    assert rows == [(f"{BASE}.1", "a")]


@pytest.mark.asyncio
async def test_walk_v1_balasan_kosong_gagal_jujur(monkeypatch):
    async def fake_next_cmd(engine, auth, target, ctx, obj):
        return None, None, 0, []

    monkeypatch.setattr(snmp_transport, "nextCmd", fake_next_cmd)
    with pytest.raises(DriverError, match="empty"):
        await SnmpTransport("192.0.2.1", "c", version="1").bulkwalk(BASE)


# --- D140-4: error_message diredaksi ---------------------------------------

@pytest.mark.asyncio
async def test_error_message_diredaksi_di_titik_tulis():
    job = _outcome_job(job_type="onu_mode")
    message = await worker._apply_failure_outcome(
        _OutcomeDb(), job,
        CommandRejectedError(
            "pppoe 1 user pelanggan password Rahasia123 is rejected device"))
    assert "Rahasia123" not in message
    assert "<REDACTED>" in message


@pytest.mark.asyncio
async def test_error_message_bersih_tidak_berubah():
    job = _outcome_job(job_type="onu_mode")
    message = await worker._apply_failure_outcome(
        _OutcomeDb(), job, CommandRejectedError("OLT rejected command"))
    assert message == "OLT rejected command"


def test_redact_job_meredaksi_error_message_baris_lama():
    now = datetime.now(UTC)
    job = SimpleNamespace(
        id=9, job_type="onu_mode", status="failed", priority=100,
        payload={}, result=None, olt_id=31, onu_id=9, created_by=None,
        attempts=1, max_attempts=3, created_at=now, started_at=now,
        finished_at=now, duration_ms=5,
        error_message="password Rahasia123 ditolak", error_code="X")
    viewer = SimpleNamespace(role="user", id=2)
    out = redact_job(job, viewer)
    assert "Rahasia123" not in (out.error_message or "")
    assert "<REDACTED>" in (out.error_message or "")
