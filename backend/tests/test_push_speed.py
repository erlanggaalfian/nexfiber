"""Speed aksi tulis operator (kasus tr069_push 85 seconds 2026-12-05).

ONU inform 5 seconds after perintah acs terkirim, tetapi job baru
selesai 85 second limit: prompt OLT lambat di bawah beban sinkron berkala
(sync_olt_metrics + metadata) dan penantian inform berjalan sesudah
CLI selesai. Perbaikan yang dipaku di sini: sinkron berkala yang baru
mulai ditunda selagi job tulis berjalan, penantian inform berjalan
bersamaan dengan CLI, dan `write` kembali begitu tanda [OK] terlihat.
"""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.drivers import errors as drv_errors
from app.services import tr069_service
from app.worker import main as worker


async def test_periodic_sync_defers_behind_active_write(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker.job_repo, "active_write_job_id", AsyncMock(return_value=999))
    monkeypatch.setattr(worker, "_defer_expired", AsyncMock(return_value=False))
    requeue = AsyncMock(return_value=True)
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized", requeue)
    job = MagicMock()
    handled = await worker._defer_periodic_behind_write(
        MagicMock(), job, olt_id=158, job_id=42, claim_token="tok")
    assert handled is True
    requeue.assert_awaited_once()
    assert "operator write job" in requeue.await_args.args[3]


async def test_periodic_sync_runs_when_no_write_active(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker.job_repo, "active_write_job_id", AsyncMock(return_value=None))
    requeue = AsyncMock(return_value=True)
    monkeypatch.setattr(worker.job_repo, "requeue_unpenalized", requeue)
    handled = await worker._defer_periodic_behind_write(
        MagicMock(), MagicMock(), olt_id=158, job_id=42, claim_token="tok")
    assert handled is False
    requeue.assert_not_awaited()


async def test_periodic_sync_fails_honestly_after_defer_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(worker.job_repo, "active_write_job_id", AsyncMock(return_value=999))
    monkeypatch.setattr(worker, "_defer_expired", AsyncMock(return_value=True))
    fail = AsyncMock()
    monkeypatch.setattr(worker, "_fail", fail)
    handled = await worker._defer_periodic_behind_write(
        MagicMock(), MagicMock(), olt_id=158, job_id=42, claim_token="tok")
    assert handled is True
    fail.assert_awaited_once()


async def test_await_registration_polls_until_device_appears(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tr069_service.asyncio, "sleep", AsyncMock())
    client = MagicMock()
    client.find_device_id = AsyncMock(side_effect=[None, None, "00259E-HG8145V5-X"])
    device_id = await tr069_service._await_registration(client, "HWTC1", "10.0.0.1")
    assert device_id == "00259E-HG8145V5-X"
    assert client.find_device_id.await_count == 3


async def test_await_registration_tolerates_acs_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tr069_service.asyncio, "sleep", AsyncMock())
    client = MagicMock()
    client.find_device_id = AsyncMock(
        side_effect=[tr069_service.acs.AcsError("nbi down"), "DEV-1"])
    device_id = await tr069_service._await_registration(client, "HWTC1", None)
    assert device_id == "DEV-1"


async def test_await_registration_cancellable() -> None:
    client = MagicMock()
    client.find_device_id = AsyncMock(return_value=None)
    task = asyncio.create_task(
        tr069_service._await_registration(client, "HWTC1", None))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


def test_write_done_re_matches_ok_marker_and_prompt() -> None:
    import re
    # Putaran 317 D1: terminator write adalah prompt kembali;
    # [OK] tanpa prompt sesudahnya belum mengakhiri pembacaan.
    assert not re.search(drv_errors.WRITE_DONE_RE, "Writing configuration into flash....[OK]")
    assert re.search(drv_errors.WRITE_DONE_RE, "Writing configuration into flash....[OK]\nZXAN#")
    assert re.search(drv_errors.WRITE_DONE_RE, "ZXAN#")
    assert not re.search(drv_errors.WRITE_DONE_RE, "Collecting configuration into memory...")
