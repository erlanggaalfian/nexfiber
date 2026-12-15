"""Putaran 32 (2026-12-04 22:10 WIB): ketahanan jalur galat worker.

Bukti journal produksi 22:14: shutdown membatalkan 2 job, lalu satu
task berakhir "galat tak tertangkap: This Session's transaction has
been rolled back due to a previous exception during flush" dari
run_job -> _execute_with_heartbeat -> akses atribut ORM. Akar: jalur
galat/finally membaca atribut ORM (job.job_type, olt.id) di atas sesi
yang transaksinya sudah di-rollback flush yang gagal, sehingga
PendingRollbackError menggantikan galat asli, pencatatan kegagalan
terlewat, dan pelepasan slot CLI (await berkunci) bisa bocor satu
hitungan permanen yang membuat _other_cli_activity menjawab True
selamanya for OLT itu.

Perbaikan yang dikunci tes ini:
- run_job menangkap job_type polos di awal dan rollback tanpa syarat
  di awal blok galat sebelum membaca atribut/query apa pun.
- Slot CLI sinkron tanpa kunci dan dilepas memakai olt_id parameter:
  pembatalan task cannot be melewati pelepasannya.
- Probe tenggat penundaan yang gagal menjawab belum kedaluwarsa,
  not meledakkan jalur galat.
- Sisa harness putaran 29: job ACS is not membangun driver dan pesan
  TimeoutError batas keras tersimpan sebagai sebab job.
"""

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.worker import main as worker


class _FakeDb:
    def __init__(self, job, olt):
        self._job = job
        self._olt = olt
        self.commits = 0
        self.rollbacks = 0
        self.poisoned = False

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        if self.poisoned:
            raise RuntimeError("PendingRollbackError simulasi")
        return None

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1
        self.poisoned = False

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


class _PoisonJob:
    """Job yang atribut job_type-nya meledak selama sesi poisoned,
    meniru muat atribut kedaluwarsa di atas transaksi ter-rollback."""

    def __init__(self, db, job_type="read_onu_status"):
        self._db = db
        self._job_type = job_type
        self.id = 88
        self.status = "running"
        self.attempts = 1
        self.max_attempts = 3
        self.olt_id = 31
        self.onu_id = None
        self.started_at = datetime.now(UTC)
        self.finished_at = None
        self.duration_ms = None
        self.error_message = None
        self.error_code = None
        self.locked_at = None
        self.locked_by = None
        self.run_after = None
        self.result = None
        self.created_by = None
        self.created_at = datetime.now(UTC)

    @property
    def job_type(self):
        if self._db.poisoned:
            raise RuntimeError(
                "This Session's transaction has been rolled back")
        return self._job_type

    @job_type.setter
    def job_type(self, value):
        self._job_type = value


def _olt():
    return SimpleNamespace(id=31, deleted_at=None, is_active=True,
                           status="online", last_error=None)


@pytest.fixture(autouse=True)
def _clean_sessions():
    worker._cli_sessions.clear()
    yield
    worker._cli_sessions.clear()


def _wire(monkeypatch, db, job, handler, driver_factory=None):
    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_lock(_olt_id):
        yield True

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(
        worker, "build_driver",
        driver_factory or (lambda olt: object()))
    monkeypatch.setattr(worker, "olt_cli_lock", fake_lock)


async def test_flush_failed_session_still_records_failure(monkeypatch):
    """Flush handler gagal membuat sesi menolak muat atribut: jalur
    galat wajib rollback dulu, lalu kegagalan asli tercatat (bukan
    PendingRollbackError yang lolos dari run_job)."""
    from app.core.exceptions import DriverError

    db = _FakeDb(None, _olt())
    job = _PoisonJob(db)
    db._job = job

    async def handler(db_, job_, olt, driver):
        db_.poisoned = True  # flush gagal: sesi menolak query/atribut
        raise DriverError("perintah device gagal")

    _wire(monkeypatch, db, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert db.rollbacks >= 1
    assert job.error_code == "DriverError"
    assert job.attempts == 1  # tercatat sebagai kegagalan sungguhan


async def test_cancelled_job_releases_cli_slot(monkeypatch):
    """Pembatalan shutdown di tengah handler: slot CLI tetap dilepas
    dan task berakhir cancelled bersih, not galat tak tertangkap
    dari akses atribut ORM di finally."""
    db = _FakeDb(None, _olt())
    job = _PoisonJob(db, job_type="sync_unconfigured")
    db._job = job
    started = asyncio.Event()

    async def handler(db_, job_, olt, driver):
        started.set()
        await asyncio.sleep(30)
        return {"ok": True}

    _wire(monkeypatch, db, job, handler)
    task = asyncio.create_task(worker.run_job(job.id, job.olt_id))
    await asyncio.wait_for(started.wait(), 5)
    assert worker._cli_sessions.get("id:31") == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert worker._cli_sessions.get("id:31", 0) == 0
    # Putaran 107 C5: shutdown mengembalikan job in-flight ke
    # queue tanpa penalti attempt; stale-release hanya cadangan
    # bila pengembalian ini gagal.
    assert job.status == "pending"
    assert job.attempts == 0


async def test_acs_job_never_builds_driver(monkeypatch):
    """Job ACS murni NBI: membangun driver mendekripsi kredensial OLT
    dan menggagalkan job ACS sehat bila ciphertext rusak; handler ACS
    wajib menerima driver None."""
    db = _FakeDb(None, _olt())
    job = _PoisonJob(db, job_type="tr069_refresh")
    db._job = job
    seen = []

    async def handler(db_, job_, olt, driver):
        seen.append(driver)
        return {"ok": True}

    def exploding_factory(olt):
        raise AssertionError("build_driver is not boleh dipanggil job ACS")

    _wire(monkeypatch, db, job, handler, driver_factory=exploding_factory)
    await worker.run_job(job.id, job.olt_id)
    assert seen == [None]
    assert job.status == "success"


async def test_hard_timeout_message_is_stored_as_cause(monkeypatch):
    """Batas keras worker: sebab yang tersimpan menyebut batas waktu
    job, not pesan internal generik."""
    db = _FakeDb(None, _olt())
    job = _PoisonJob(db)
    db._job = job

    async def handler(db_, job_, olt, driver):
        await asyncio.sleep(30)
        return {"ok": True}

    monkeypatch.setattr(worker, "JOB_TIMEOUT_S", 0.05)
    _wire(monkeypatch, db, job, handler)
    await worker.run_job(job.id, job.olt_id)
    # Putaran 104 C5: batas keras worker adalah JobTimeoutError
    # khusus, bukan TimeoutError polos bukti konektivitas.
    assert job.error_code == "JobTimeoutError"
    assert "stopped at the" in job.error_message


async def test_defer_probe_failure_answers_not_expired():
    """Probe progres tenggat yang gagal (DB bermasalah) menjawab
    belum kedaluwarsa: jalur galat pemanggil is not ikut meledak."""

    class _BrokenDb:
        async def scalar(self, *_a, **_kw):
            raise RuntimeError("koneksi DB putus")

    job = SimpleNamespace(
        id=5, olt_id=31, created_at=datetime.now(UTC))
    assert await worker._defer_expired(
        _BrokenDb(), job, worker.CLI_JOB_TYPES) is False


def test_cli_slot_helpers_are_synchronous():
    """Slot CLI tanpa titik await: pembatalan is not punya celah untuk
    melewati pelepasan di finally."""
    import inspect

    assert not inspect.iscoroutinefunction(worker._acquire_cli_slot)
    assert not inspect.iscoroutinefunction(worker._release_cli_slot)
    worker._acquire_cli_slot("id:31")
    worker._acquire_cli_slot("id:31")
    worker._release_cli_slot("id:31")
    assert worker._cli_sessions["id:31"] == 1
    worker._release_cli_slot("id:31")
    assert "id:31" not in worker._cli_sessions
