"""Putaran 533 (C/D): cap inform/task ACS masa depan bukan bukti.

parse_last_inform meneruskan cap masa depan apa adanya. Penentu
seri device (485), hitungan online 24 jam (481), dan cap subtree
(494) sudah menilai cap begitu tidak terbaca, tetapi gerbang
bukti penantian job ACS belum: _lastInform masa depan memenuhi
inform >= awal pengiriman sehingga antrean kosong (task dihapus
operator di ACS) terbaca terkuras/terpasang, reboot terbaca
sudah boot, dan device terbaca terdaftar ulang, padahal inform
itu belum terjadi. Timestamp task tulis masa depan juga lolos
saringan task lama (lebih besar dari akhir pengiriman) sehingga
task yang masih terantre tidak menahan bukti terkuras.
"""

from datetime import UTC, datetime, timedelta

import pytest

from app.services import genieacs_service as acs
from app.services import tr069_service as tr069


def _future() -> str:
    return (datetime.now(UTC) + timedelta(days=1)).isoformat()


class _FakeClient:
    def __init__(self, pending, inform):
        self._pending = pending
        self._inform = inform

    async def pending_tasks(self, _device_id):
        return self._pending

    async def get_device(self, _device_id, projection=None):
        return {"_lastInform": self._inform}


def _shorten_waits(monkeypatch):
    monkeypatch.setattr(tr069, "ACS_QUEUED_WAIT_S", 0.05)
    monkeypatch.setattr(tr069, "ACS_QUEUED_POLL_S", 0.01)
    monkeypatch.setattr(tr069, "REBOOT_BOOT_WAIT_S", 0.05)
    monkeypatch.setattr(tr069, "REBOOT_BOOT_POLL_S", 0.01)
    monkeypatch.setattr(tr069, "DELETE_DEVICE_REREGISTER_WAIT_S", 0.05)
    monkeypatch.setattr(tr069, "DELETE_DEVICE_REREGISTER_POLL_S", 0.01)


def test_parse_last_inform_masa_depan_tidak_terbaca():
    assert acs.parse_last_inform(_future()) is None
    past = datetime.now(UTC) - timedelta(hours=1)
    assert acs.parse_last_inform(past.isoformat()) == past


@pytest.mark.asyncio
async def test_antrean_kosong_inform_masa_depan_bukan_bukti_terpasang(
        monkeypatch):
    _shorten_waits(monkeypatch)
    now = datetime.now(UTC)
    client = _FakeClient([], _future())
    assert await tr069._await_acs_queue_drain(
        client, "dev1", now - timedelta(minutes=1), now) is False


@pytest.mark.asyncio
async def test_task_tulis_timestamp_masa_depan_menahan_bukti_terkuras(
        monkeypatch):
    _shorten_waits(monkeypatch)
    now = datetime.now(UTC)
    pending = [{"name": "setParameterValues", "timestamp": _future()}]
    inform = (now - timedelta(seconds=30)).isoformat()
    client = _FakeClient(pending, inform)
    assert await tr069._await_acs_queue_drain(
        client, "dev1", now - timedelta(minutes=1), now) is False


@pytest.mark.asyncio
async def test_inform_masa_depan_bukan_bukti_boot_reboot(monkeypatch):
    _shorten_waits(monkeypatch)
    now = datetime.now(UTC)
    client = _FakeClient([], _future())
    assert await tr069._await_reboot_boot(
        client, "dev1", now - timedelta(minutes=1), now,
        queued=False) is False


@pytest.mark.asyncio
async def test_inform_masa_depan_bukan_bukti_daftar_ulang(monkeypatch):
    _shorten_waits(monkeypatch)
    now = datetime.now(UTC)
    client = _FakeClient([], _future())
    assert await tr069._await_device_reregistration(
        client, "dev1", now - timedelta(minutes=1)) is False
