"""Putaran 155 area C (job/worker) dan D (integrasi device).

C155-1: pembatalan (shutdown worker/batas keras) yang tiba
selama await penanganan galat run_job — rollback, probe
penolakan sesi, pencatatan kegagalan — lolos sebagai
CancelledError (BaseException di Python 3.12, is not tertangkap
except Exception) dan melewati _shutdown_requeue: job
tertinggal running sampai stale-release 15-minute time limit
memulihkannya, not kembali ke queue tanpa penalti
seketika seperti pembatalan di handler. Koneksi pool
cli_read_session juga bocor on jalur yang sama: penutupan
berada di try/finally kedua yang is not pernah dimasuki saat
registrasi ter-cancel.

C155-2: _duration_ms mengurangkan cap sadar zone dengan token
klaim naif: TypeError menggagalkan penandaan terminal job.

D155-1: pola token CLI memakai \\w/\\d Unicode: nama profil/
tipe dan nama UNI berhuruf/digit Unicode diterima API lalu
ditolak CLI device ASCII or menyimpang DB vs device.

D155-2: field *_error hasil job disimpan str(exc)[:300] tanpa
redaksi dan keluar lewat JobOut tanpa melewati redact_job:
pesan galat yang membawa Value rahasia bocor ke hasil job.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.core import db as db_module
from app.core.exceptions import DriverError, SessionRefusedError
from app.core.serial import is_valid_cli_token
from app.drivers.errors import CommandValidationError
from app.drivers.types import OltHealth
from app.drivers.zte_onu_actions import validate_profile_name, validate_uni
from app.repositories import job_repo, olt_repo
from app.schemas.speed_profile import SpeedProfileCreate
from app.services import olt_onboarding, sync_service
from app.worker import main as worker

NOW = datetime(2026, 12, 8, 4, 0, tzinfo=UTC)
SECRET_MSG = 'Device menolak: password "frasa rahasia pelanggan" is not cocok'


# --- C155-1: pembatalan selama penanganan galat run_job ------------------------

class _FakeDb:
    """Pola wiring run_job putaran 122: get/scalar/commit/rollback
    dan execute update yang menerapkan Value ke stub job."""

    def __init__(self, job, olt, *, rollback_cancelled: bool = False):
        self._job = job
        self._olt = olt
        self.rollback_cancelled = rollback_cancelled
        self.commits = 0
        self.rollbacks = 0

    async def get(self, model, _ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        return None

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1
        if self.rollback_cancelled:
            raise asyncio.CancelledError()

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _job_stub():
    return SimpleNamespace(
        id=155, job_type="read_onu_running_config", status="running",
        attempts=1, max_attempts=3, olt_id=31,
        started_at=datetime.now(UTC), finished_at=None,
        duration_ms=None, error_message=None, error_code=None,
        locked_at=None, locked_by=None, run_after=None, result=None,
        created_by=None, onu_id=None, created_at=None,
        first_claimed_at=None,
    )


def _wire(monkeypatch, job, handler, *, rollback_cancelled=False):
    db = _FakeDb(job, SimpleNamespace(
        id=31, deleted_at=None, is_active=True, status="online",
        last_error=None, host="192.0.2.1", cli_port=22, snmp_port=161),
        rollback_cancelled=rollback_cancelled)

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_lock(_olt_id):
        yield True

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_lock)
    worker._cli_sessions.clear()
    return db


@pytest.mark.asyncio
async def test_pembatalan_di_rollback_mengembalikan_antrean(monkeypatch):
    job = _job_stub()

    async def handler(_db, _job, _olt, _driver):
        raise DriverError("device is not menjawab")

    _wire(monkeypatch, job, handler, rollback_cancelled=True)
    with pytest.raises(asyncio.CancelledError):
        await worker.run_job(job.id, job.olt_id)
    # Bukan tertinggal running menunggu stale-release: kembali
    # ke queue tanpa penalti seperti pembatalan di handler.
    assert job.status == "pending"
    assert job.attempts == 0


@pytest.mark.asyncio
async def test_pembatalan_di_probe_penolakan_sesi_mengembalikan_antrean(
        monkeypatch):
    job = _job_stub()

    async def handler(_db, _job, _olt, _driver):
        raise SessionRefusedError(
            "CLI login rejected by the device; check the OLT CLI credentials",
            auth_refused=True)

    async def _proven_cancelled(*_a, **_kw):
        raise asyncio.CancelledError()

    _wire(monkeypatch, job, handler)
    monkeypatch.setattr(worker, "_credentials_recently_proven",
                        _proven_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0


@pytest.mark.asyncio
async def test_pembatalan_di_pencatatan_kegagalan_mengembalikan_antrean(
        monkeypatch):
    job = _job_stub()

    async def handler(_db, _job, _olt, _driver):
        raise DriverError("device is not menjawab")

    async def _fail_cancelled(*_a, **_kw):
        raise asyncio.CancelledError()

    _wire(monkeypatch, job, handler)
    monkeypatch.setattr(worker, "_fail", _fail_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0


@pytest.mark.asyncio
async def test_cli_read_session_menutup_koneksi_saat_pembatalan(monkeypatch):
    closed = []

    class _Conn:
        async def exec_driver_sql(self, _sql):
            raise asyncio.CancelledError()

        async def close(self):
            closed.append(True)

    class _Engine:
        async def connect(self):
            return _Conn()

    monkeypatch.setattr(db_module, "engine", _Engine())
    entered = False
    with pytest.raises(asyncio.CancelledError):
        async with db_module.cli_read_session("dkey-155"):
            entered = True
    assert entered is False
    assert closed == [True]  # koneksi pool tidak bocor


# --- D155-2: siklus metrik -----------------------------------------------------

class _MetricsDb:
    async def rollback(self):
        return None

    async def commit(self):
        return None

    async def refresh(self, _olt):
        return None


class _MetricsDriver:
    async def fetch_inventory(self):
        raise DriverError(SECRET_MSG)

    async def fetch_optical(self, *_args):
        return []

    async def fetch_provisioning(self):
        return None

    async def fetch_health(self):
        return OltHealth()

    async def list_pon_ports(self):
        return []


def _metrics_olt():
    return SimpleNamespace(
        id=1, host="10.0.0.1", cli_port=22, snmp_port=161,
        last_full_inventory_at=None, cpu_pct=None, ram_pct=None,
        temperature_c=None, uptime_seconds=None, software_version=None,
        sys_name=None, sys_location=None, cards=[], uplink_ports=[],
        health_cli_at=None, health_snmp_at=None, status="offline",
        last_sync_at=None, last_error="lama")


@pytest.mark.asyncio
async def test_siklus_metrik_inventory_error_teredaksi(monkeypatch):
    async def _pre_fetch(_db, _olt):
        return {}

    async def _optical(_db, _olt, _driver, **_kwargs):
        return {"olt_marked_ok": True}

    async def _metadata(_db, _olt, _driver, **_kwargs):
        return {}

    async def _noop(*_args, **_kwargs):
        return None

    async def _zero(*_args, **_kwargs):
        return 0

    @asynccontextmanager
    async def _lock(_dkey, **_kwargs):
        yield True

    monkeypatch.setattr(sync_service, "_adoption_pre_fetch", _pre_fetch)
    monkeypatch.setattr(sync_service, "sync_onu_optical", _optical)
    monkeypatch.setattr(sync_service.onboarding_sync, "sync_onu_metadata",
                        _metadata)
    monkeypatch.setattr(sync_service, "snmp_device_lock", _lock)
    monkeypatch.setattr(olt_repo, "lock_olt_for_write_phase", _noop)
    monkeypatch.setattr(sync_service, "_upsert_pon_ports", _noop)
    monkeypatch.setattr(sync_service, "_refresh_pon_oper_states", _zero)

    result = await sync_service.sync_olt_metrics(
        _MetricsDb(), _metrics_olt(), _MetricsDriver())
    assert result["inventory_failed"] is True
    assert "rahasia" not in result["inventory_error"]
    assert "<REDACTED>" in result["inventory_error"]


# --- D155-2: rantai onboarding dan helper redaksi ------------------------------

class _AdvanceDb:
    def __init__(self, job):
        self._job = job

    async def get(self, _model, _key):
        return self._job

    async def execute(self, stmt, *_a, **_kw):
        # Bacaan kolom Job rantai (putaran 597), bukan db.get.
        job = self._job
        return SimpleNamespace(first=lambda: job)

    async def scalar(self, _stmt):
        return 3


def _chain_at_metrics(**stage_flags):
    record = olt_onboarding._blank(NOW, "test", created_by=7)
    record["state"] = "running"
    stage = next(s for s in record["stages"] if s["key"] == "olt_metrics")
    for earlier in record["stages"]:
        if earlier is stage:
            break
        earlier["status"] = "success"
    stage["status"] = "running"
    stage["job_id"] = 5
    stage.update(stage_flags)
    return record, stage


@pytest.mark.asyncio
async def test_rantai_inventory_error_teredaksi():
    record, stage = _chain_at_metrics(inventory_retried=True)
    job = SimpleNamespace(
        status="success",
        result={"inventory_failed": True, "inventory_error": SECRET_MSG},
        finished_at=NOW, error_message=None)
    changed = await olt_onboarding._advance_one(_AdvanceDb(job), 1, record)
    assert changed is True
    assert stage["status"] == "failed"
    assert "rahasia" not in stage["error"]
    assert "<REDACTED>" in stage["error"]


@pytest.mark.asyncio
async def test_rantai_job_gagal_error_teredaksi():
    record, stage = _chain_at_metrics(retried=True)
    job = SimpleNamespace(
        status="failed", result=None, finished_at=NOW,
        error_message=SECRET_MSG)
    changed = await olt_onboarding._advance_one(_AdvanceDb(job), 1, record)
    assert changed is True
    assert stage["status"] == "failed"
    assert "rahasia" not in stage["error"]
    assert "<REDACTED>" in stage["error"]


def test_redacted_error_text_redaksi_sebelum_potong():
    from app.drivers.errors import redacted_error_text

    # Frasa terkuotasi yang melewati batas potong: redaksi harus
    # jalan atas teks utuh, bukan potongannya.
    text = "x" * 290 + ' password "frasa rahasia pelanggan"'
    out = redacted_error_text(text)
    assert len(out) <= 300
    assert "rahasia" not in out


# --- D155-1: token CLI ASCII ---------------------------------------------------

def test_token_cli_unicode_ditolak():
    assert is_valid_cli_token("Pröfil-Ü") is False
    assert is_valid_cli_token("PROFILE_1-UP") is True
    with pytest.raises(CommandValidationError):
        validate_profile_name("Pröfil-Ü")
    assert validate_profile_name("SMARTOLT-10M_UP") == "SMARTOLT-10M_UP"


def test_skema_profil_unicode_ditolak():
    with pytest.raises(ValidationError):
        SpeedProfileCreate.model_validate(
            {"name": "Pröfil-Ü", "direction": "up", "speed_kbps": 1024})


def test_uni_digit_unicode_ditolak():
    with pytest.raises(CommandValidationError):
        validate_uni("eth_٠/١")
    assert validate_uni("eth_0/1") == "eth_0/1"


# --- C155-2: durasi token naif --------------------------------------------------

def test_duration_ms_token_naif():
    started = datetime(2026, 12, 8, 3, 0, 0)  # naif, dibaca UTC
    finished = started.replace(tzinfo=UTC) + timedelta(seconds=90)
    assert job_repo._duration_ms(started, finished) == 90_000
    assert job_repo._duration_ms(None, finished) is None
