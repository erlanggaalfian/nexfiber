"""Putaran 602 (job/worker: keandalan penundaan).

Kedaluwarsa penundaan tanpa penalti (DeferExpiredError) dimaksudkan
menutup job jujur sebagai gagal: batas 30 menit tanpa progres /
2 jam absolut ada supaya job tulis operator tidak berputar
berjam-jam mengunci baris ONU, dan pesan galatnya sendiri berbunyi
"never finished". Tetapi DeferExpiredError tidak masuk
PERMANENT_ERRORS, jadi _apply_failure_outcome tidak menutup
attempts ke max_attempts untuk job non-berkala: mark_failed
mengembalikan job ke pending dengan backoff dan mengosongkan
first_claimed_at, sehingga percobaan berikutnya mendapat anggaran
penundaan segar penuh. Job tulis ber-max_attempts 3 bisa menunda
tiga siklus penuh (sampai ~6 jam absolut) sebelum terminal,
persis keadaan yang batas penundaan ada untuk mencegahnya.

Perbaikan: DeferExpiredError masuk PERMANENT_ERRORS, sama seperti
kelas pra-device lain yang sudah memuatnya (_PRE_DEVICE_ERRORS dan
PRE_DEVICE_ERROR_CODES). Kegagalan transien sungguhan (DriverError)
tetap di-retry dengan backoff seperti sebelumnya.
"""

from types import SimpleNamespace

import pytest

from app.core.exceptions import DeferExpiredError, DriverError
from app.worker import main as worker


class _Db:
    """Sesi palsu: _apply_failure_outcome jalur ini tidak boleh
    menyentuh DB (bukan konflik unik, bukan bukti konektivitas,
    bukan zombie)."""

    def __init__(self):
        self.execute_calls = 0
        self.get_calls = 0

    async def execute(self, stmt):
        self.execute_calls += 1
        return SimpleNamespace(rowcount=1)

    async def get(self, *args, **kwargs):
        self.get_calls += 1
        return None


def _write_job():
    # Job tulis operator non-berkala, percobaan pertama dari tiga:
    # bentuk yang sebelumnya lolos ke siklus penundaan berikutnya.
    return SimpleNamespace(
        id=7, job_type="authorize_onu", attempts=1, max_attempts=3,
        onu_id=11, olt_id=5, created_by=3)


def test_defer_expired_is_permanent():
    assert DeferExpiredError in worker.PERMANENT_ERRORS


@pytest.mark.asyncio
async def test_defer_expired_closes_write_job_terminally():
    job = _write_job()
    db = _Db()
    message = await worker._apply_failure_outcome(
        db, job,
        DeferExpiredError(
            "Job deferral exceeded the 30-minute limit; "
            "this OLT CLI write session never became free"))
    # attempts ditutup ke max_attempts: mark_failed sesudahnya
    # menandai failed terminal, bukan pending siklus penundaan baru.
    assert job.attempts == job.max_attempts
    assert "never became free" in message
    # Bukan bukti OLT tidak terjangkau: tidak ada penanda status.
    assert db.execute_calls == 0
    assert db.get_calls == 0


@pytest.mark.asyncio
async def test_transient_driver_error_still_retries():
    # Kontrol: kegagalan device sesaat tetap memakai anggaran
    # retry/backoff biasa, tidak ikut ditutup permanen.
    job = _write_job()
    db = _Db()
    await worker._apply_failure_outcome(
        db, job, DriverError("CLI connection dropped mid-command"))
    assert job.attempts == 1
