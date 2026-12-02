"""Konkurensi CLI worker (keputusan pemilik 2026-12-02): job CLI baca
berjalan paralel tanpa batas sesi per OLT (perangkat yang menentukan
batasnya lewat penolakan sesi), job tulis tetap serial lewat kunci
advisory, dan penolakan sesi oleh OLT menunda job (bukan gagal) selama
ada sesi lain yang aktif.

Sebelumnya SEMUA job CLI per OLT diserialkan satu sesi: scan unconfigured
tiap menit (~15 dtk) dan metrics 15 menit (~150 dtk) membuat job lain
menunggu berulang kali (antrean terlihat di UI 2026-12-02 11:33).
"""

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

    async def get(self, model, ident, **_kw):
        return self._job if model.__name__ == "Job" else self._olt

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1

    async def flush(self):
        return None


def _job(job_type="sync_unconfigured", attempts=1):
    return SimpleNamespace(
        id=77, job_type=job_type, status="running", attempts=attempts,
        max_attempts=3, olt_id=31, started_at=datetime.now(UTC),
        finished_at=None, duration_ms=None, error_message=None,
        error_code=None, locked_at=None, locked_by=None, run_after=None,
        result=None,
    )


def _olt():
    return SimpleNamespace(id=31, deleted_at=None, is_active=True,
                           status="online", last_error=None)


@pytest.fixture(autouse=True)
def _clean_sessions():
    worker._cli_sessions.clear()
    yield
    worker._cli_sessions.clear()


def _wire(monkeypatch, job, handler, lock_acquired=True):
    db = _FakeDb(job, _olt())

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
    """Job baca tidak menunggu kunci tulis: sesi baca paralel dengan tulis."""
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
    """Dua sesi config tidak boleh bersamaan: job tulis menunggu giliran."""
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
    jalan; batasnya hanya penolakan perangkat itu sendiri."""
    job = _job("read_onu_status")
    called = []

    async def handler(db, job_, olt, driver):
        called.append(job_.id)
        return {"ok": True}

    worker._cli_sessions[31] = 20  # jauh di atas batas lama 3
    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert called == [job.id]
    assert job.status == "success"


async def test_refusal_with_active_session_postpones(monkeypatch):
    """OLT menolak sesi baru selagi sesi lain aktif: tunda, bukan gagal."""
    job = _job("read_onu_running_config")

    async def handler(db, job_, olt, driver):
        raise ConnectionResetError("telnet connection closed")

    worker._cli_sessions[31] = 1  # sesi lain sedang aktif
    db = _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.status == "pending"
    assert job.attempts == 0
    assert "menolak sesi CLI" in job.error_message
    assert db.rollbacks >= 1  # tulisan parsial handler tidak ikut commit


async def test_refusal_alone_is_real_failure(monkeypatch):
    """Kegagalan koneksi tanpa sesi lain aktif = kegagalan sungguhan
    (mis. kredensial salah / OLT mati), masuk jalur retry/backoff biasa."""
    job = _job("read_onu_running_config")

    async def handler(db, job_, olt, driver):
        raise ConnectionResetError("telnet connection closed")

    _wire(monkeypatch, job, handler)
    await worker.run_job(job.id, job.olt_id)
    assert job.error_code == "ConnectionResetError"
    assert job.attempts == 1  # percobaan terbakar: bukan penundaan antre


def test_refusal_classification():
    assert worker._is_session_refusal(ConnectionResetError("x"))
    assert worker._is_session_refusal(EOFError("telnet connection closed"))
    assert worker._is_session_refusal(TimeoutError("x"))

    class NetmikoAuthenticationException(Exception):
        pass

    assert worker._is_session_refusal(NetmikoAuthenticationException("Login failed"))
    assert not worker._is_session_refusal(ValueError("validasi"))
