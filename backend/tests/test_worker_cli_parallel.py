"""Konkurensi CLI worker (keputusan pemilik 2026-12-02): job CLI baca
berjalan paralel tanpa batas sesi per OLT (device yang menentukan
batasnya lewat penolakan sesi), job tulis tetap serial lewat kunci
advisory, dan penolakan sesi oleh OLT menunda job (not gagal) selama
ada sesi lain yang aktif.

Sebelumnya SEMUA job CLI per OLT diserialkan satu sesi: scan unconfigured
tiap-minute time limit (~15 dtk) dan metrics 15-minute time limit (~150 dtk) membuat job lain
menunggu berulang kali (queue terlihat di UI 2026-12-02 11:33).
"""

from contextlib import asynccontextmanager
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.worker import main as worker


class _FakeDb:
    def __init__(self, job, olt, other_running_job_id=None):
        self._job = job
        self._olt = olt
        self.other_running_job_id = other_running_job_id
        self.commits = 0
        self.rollbacks = 0

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def scalar(self, _stmt, *_a, **_kw):
        # Probe aktivitas CLI lain di DB: job running milik worker lain
        # (atau None). Kunci advisory memakai scalar yang sama; nilai
        # ini cukup untuk membuktikan jalur DB-nya.
        return self.other_running_job_id

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def flush(self):
        return None

    async def execute(self, stmt, *_a, **_kw):
        """UPDATE bersyarat job_repo: terapkan Value ke job palsu bila
        klaimnya masih aktif (status running), rowcount 0 bila is not —
        meniru syarat fencing (id, status, started_at) di SQL nyata."""
        if getattr(stmt, "is_update", False) \
                and stmt.table.name == "olts":
            # Penanda unreachable UPDATE dua kolom (591): terapkan ke
            # namespace OLT palsu, bukan ke job (status-nya fencing).
            for column, value in stmt._values.items():
                if column.key != "updated_at":
                    setattr(self._olt, column.key,
                            getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        if getattr(stmt, "is_update", False):
            if self._job.status != "running":
                return SimpleNamespace(rowcount=0)
            for column, value in stmt._values.items():
                setattr(self._job, column.key,
                        getattr(value, "value", value))
            return SimpleNamespace(rowcount=1)
        return SimpleNamespace(rowcount=0)


def _job(job_type="sync_unconfigured", attempts=1):
    return SimpleNamespace(
        id=77, job_type=job_type, status="running", attempts=attempts,
        max_attempts=3, olt_id=31, started_at=datetime.now(UTC),
        finished_at=None, duration_ms=None, error_message=None,
        error_code=None, locked_at=None, locked_by=None, run_after=None,
        result=None, created_by=None,
    )


def _olt():
    return SimpleNamespace(id=31, deleted_at=None, is_active=True,
                           status="online", last_error=None)


@pytest.fixture(autouse=True)
def _clean_sessions():
    worker._cli_sessions.clear()
    yield
    worker._cli_sessions.clear()


def _wire(monkeypatch, job, handler, lock_acquired=True, other_running_job_id=None):
    db = _FakeDb(job, _olt(), other_running_job_id=other_running_job_id)

    @asynccontextmanager
    async def fake_session():
        yield db

    @asynccontextmanager
    async def fake_lock(_olt_id):
        yield lock_acquired

    monkeypatch.setattr(worker, "SessionLocal", lambda: fake_session())
    monkeypatch.setattr(worker, "HANDLERS", {job.job_type: handler})
    monkeypatch.setattr(worker, "build_driver", lambda olt: object())
    monkeypatch.setattr(worker, "olt_cli_lock", fake_lock)
    return db


async def test_read_job_runs_despite_write_lock_busy(monkeypatch):
    """Job baca is not menunggu kunci tulis: sesi baca paralel dengan tulis."""
    job = _job("sync_unconfigured")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire(monkeypatch, job, handler, lock_acquired=False)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"


async def test_write_job_requeues_when_write_lock_busy(monkeypatch):
    """Dua sesi config is not boleh bersamaan: job tulis menunggu giliran."""
    job = _job("authorize_onu")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    _wire(monkeypatch, job, handler, lock_acquired=False)
    await worker.run_job(job.id, job.olt_id)
    assert called == []
    assert job.status == "pending"
    assert job.attempts == 0  # antre, bukan gagal: percobaan tidak terbakar


async def test_no_session_cap_per_olt(monkeypatch):
    """Tidak ada batas sesi CLI per OLT: banyak sesi baca bersamaan semuanya
    jalan; batasnya only penolakan device itu sendiri."""
    job = _job("read_onu_status")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    worker._cli_sessions["id:31"] = 20  # jauh di atas batas lama 3
    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"


async def test_refusal_with_active_session_postpones(monkeypatch):
    """OLT menolak sesi baru selagi sesi lain aktif: tunda, not gagal."""
    from app.core.exceptions import SessionRefusedError

    job = _job("read_onu_running_config")

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError("telnet connection closed")

    worker._cli_sessions["id:31"] = 1  # sesi lain sedang aktif
    db = _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0
    assert "rejected a new CLI session" in job.error_message
    assert db.rollbacks >= 1  # tulisan parsial handler tidak ikut commit


async def test_refusal_deferred_by_other_worker_job_in_db(monkeypatch):
    """Sesi lain milik worker/proses lain is not terlihat hitungan memori
    proses ini, tetapi terlihat sebagai job running di DB: penolakan
    tetap ditunda, not dihitung gagal."""
    from app.core.exceptions import SessionRefusedError

    job = _job("read_onu_running_config")

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError("connection refused")

    _wire(monkeypatch, job, handler, other_running_job_id=999)
    await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0
    assert "rejected a new CLI session" in job.error_message


async def test_refusal_alone_is_real_failure(monkeypatch):
    """Kegagalan koneksi tanpa sesi lain aktif = kegagalan sungguhan
    (mis. kredensial salah / OLT mati), masuk jalur retry/backoff biasa."""
    from app.core.exceptions import SessionRefusedError

    job = _job("read_onu_running_config")

    async def handler(db, job_, olt, driver):
        raise SessionRefusedError("telnet connection closed")

    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "SessionRefusedError"
    assert job.attempts == 1  # percobaan terbakar: bukan penundaan antre


async def test_midcommand_reset_with_active_session_is_real_failure(monkeypatch):
    """Koneksi reset di TENGAH perintah not penolakan sesi baru:
    perintah bisa sudah teraplikasi sebagian, jadi kegagalannya harus
    menghitung percobaan (retry terbatas), not ditunda tanpa akhir
    selama ada sesi lain aktif."""
    job = _job("authorize_onu")

    async def handler(db, job_, olt, driver):
        raise ConnectionResetError("connection reset mid-command")

    worker._cli_sessions["id:31"] = 1  # sesi lain sedang aktif
    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "ConnectionResetError"
    assert job.attempts == 1  # terbakar: bukan penundaan antre


async def test_job_timeout_fails_instead_of_hanging(monkeypatch):
    """Job yang menggantung di luar batas transport diputus batas keras
    eksekusi dan masuk jalur gagal/retry, not memegang slot selamanya
    sambil heartbeat memperbarui kuncinya."""
    import asyncio

    job = _job("read_onu_status")

    async def handler(db, job_, olt, driver):
        await asyncio.sleep(30)
        return {"ok": True}

    monkeypatch.setattr(worker, "JOB_TIMEOUT_S", 0.05)
    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "JobTimeoutError"
    assert job.attempts == 1


async def test_fail_with_missing_job_row_does_not_crash():
    """Baris job yang hilang saat mencatat kegagalan is not boleh
    meledakkan _fail dan menyembunyikan galat aslinya."""

    class _GoneDb:
        async def rollback(self):
            pass

        async def get(self, *_a, **_kw):
            return None

    await worker._fail(_GoneDb(), 4242, RuntimeError("asli"))


def test_refusal_classification():
    from app.core.exceptions import SessionRefusedError, wrap_connect_error

    assert worker._is_session_refusal(SessionRefusedError("x"))

    class NetmikoAuthenticationException(Exception):
        pass

    assert worker._is_session_refusal(NetmikoAuthenticationException("Login failed"))
    # Kegagalan di tengah perintah bukan penolakan sesi baru.
    assert not worker._is_session_refusal(ConnectionResetError("x"))
    assert not worker._is_session_refusal(EOFError("telnet connection closed"))
    assert not worker._is_session_refusal(TimeoutError("x"))
    assert not worker._is_session_refusal(ValueError("validasi"))
    # Fase connect membungkus kegagalan koneksi menjadi penolakan sesi;
    # galat bentuk lain diteruskan apa adanya.
    assert isinstance(wrap_connect_error(ConnectionResetError("x")), SessionRefusedError)
    assert isinstance(wrap_connect_error(TimeoutError("x")), SessionRefusedError)
    bug = ValueError("bug")
    assert wrap_connect_error(bug) is bug


def test_transient_driver_result_is_retryable_not_permanent():
    """`write` is not selesai (timeout) after perintah teraplikasi
    must be diulang worker, not ditutup permanen seperti penolakan
    perintah oleh device."""
    from app.core.exceptions import CommandRejectedError, DriverError
    from app.drivers.errors import result_error
    from app.drivers.types import DriverResult

    transient = DriverResult(success=False, raw_command="write", raw_output="",
                             message="write is not selesai", transient=True)
    err = result_error(transient)
    assert isinstance(err, DriverError)
    assert not isinstance(err, CommandRejectedError)
    assert not isinstance(err, worker.PERMANENT_ERRORS)

    rejected = DriverResult(success=False, raw_command="x", raw_output="",
                            message="rejected")
    assert isinstance(result_error(rejected), CommandRejectedError)


async def test_mark_success_clears_previous_error():
    """Job yang berhasil after percobaan gagal is not boleh tetap
    membawa pesan galat percobaan sebelumnya di JobOut/Logs."""
    from app.repositories import job_repo

    job = _job("read_onu_status")
    job.error_message = "percobaan pertama gagal"
    job.error_code = "DriverError"
    job.locked_at = datetime.now(UTC)
    job.locked_by = "worker"

    class _Result:
        rowcount = 1

    class _Db:
        async def execute(self, _stmt):
            return _Result()

        async def commit(self):
            pass

        async def rollback(self):
            pass

    await job_repo.mark_success(_Db(), job, {"ok": True})
    assert job.status == "success"
    assert job.error_message is None
    assert job.error_code is None
    assert job.locked_at is None
    assert job.locked_by is None
