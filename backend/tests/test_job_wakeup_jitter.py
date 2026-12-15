"""Jitter backoff + wakeup LISTEN/NOTIFY worker (audit area e, 2026-12-03).

Retry tanpa jitter membuat semua job yang gagal bersamaan menghantam
OLT on seconds yang sama; polling murni membuat job interaktif
menunggu sisa jeda polling. Tes ini memaku: backoff tetap
eksponensial dengan lantai separuh basis, jeda antre sesi sibuk
tersebar, callback pg_notify membangunkan loop klaim seketika, dan
migrasi trigger notify installed di atas head sebelumnya.
"""

import asyncio
from datetime import timedelta
from pathlib import Path

from app.repositories.job_repo import backoff_delay
from app.worker.main import _wait_wake, _wake_callback, busy_retry_delay


def test_backoff_delay_equal_jitter_bounds():
    # Percobaan 1: basis 30 dtk -> jeda 15..30 dtk.
    assert backoff_delay(1, jitter=0.0) == timedelta(seconds=15)
    assert backoff_delay(1, jitter=1.0) == timedelta(seconds=30)
    assert backoff_delay(1, jitter=0.5) == timedelta(seconds=22.5)
    # Percobaan 2: basis 60 dtk -> jeda 30..60 dtk (tidak pernah
    # lebih cepat dari lantai percobaan 1, urutan backoff terjaga).
    assert backoff_delay(2, jitter=0.0) == timedelta(seconds=30)
    assert backoff_delay(2, jitter=1.0) == timedelta(seconds=60)
    # Jitter di luar 0..1 di-clamp, bukan mengacaukan jeda.
    assert backoff_delay(1, jitter=99) == timedelta(seconds=30)
    assert backoff_delay(1, jitter=-5) == timedelta(seconds=15)


def test_backoff_delay_random_within_window():
    for _ in range(50):
        delay = backoff_delay(3)
        assert timedelta(seconds=60) <= delay <= timedelta(seconds=120)


def test_busy_retry_delay_spreads():
    delays = {busy_retry_delay() for _ in range(50)}
    assert all(timedelta(seconds=3) <= d <= timedelta(seconds=8) for d in delays)
    assert len(delays) > 10  # benar-benar tersebar, bukan nilai tetap


async def test_wait_wake_returns_immediately_on_notify():
    stop = asyncio.Event()
    wake = asyncio.Event()
    callback = _wake_callback(wake)
    callback(object(), 123, "nexfiber_jobs", "42")  # bentuk callback asyncpg
    # Notify yang tiba sebelum wait tidak hilang: wait langsung kembali.
    await asyncio.wait_for(_wait_wake(stop, wake, timeout=30), timeout=1)
    assert not wake.is_set()  # dibersihkan untuk putaran berikutnya


async def test_wait_wake_times_out_without_notify():
    stop = asyncio.Event()
    wake = asyncio.Event()
    await asyncio.wait_for(_wait_wake(stop, wake, timeout=0.05), timeout=1)
    # Timeout polos: tidak ada yang terpicu, wake dibersihkan
    # untuk putaran berikutnya (putaran 331 F: assert eksplisit,
    # bukan hanya tidak menggantung).
    assert not stop.is_set()
    assert not wake.is_set()


async def test_wait_wake_returns_on_stop():
    stop = asyncio.Event()
    wake = asyncio.Event()
    stop.set()
    await asyncio.wait_for(_wait_wake(stop, wake, timeout=30), timeout=1)
    assert stop.is_set()
    assert not wake.is_set()


def test_notify_migration_chains_from_previous_head():
    versions = Path(__file__).resolve().parents[1] / "alembic" / "versions"
    migration = versions / "g4a5b6c7d8e9_job_pending_notify.py"
    text = migration.read_text()
    assert 'down_revision: Union[str, None] = "f3a4b5c6d7e8"' in text
    assert "pg_notify('nexfiber_jobs'" in text
    assert "WHEN (NEW.status = 'pending')" in text
    assert "DROP TRIGGER IF EXISTS trg_jobs_notify_pending" in text
