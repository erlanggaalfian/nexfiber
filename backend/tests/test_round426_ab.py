"""Putaran 426 A: heartbeat worker ber-cap masa depan bukan bukti hidup.

GET /api/system/status menilai worker_alive dari
``now - last < WORKER_ALIVE`` satu sisi: cap heartbeat di masa
depan (jam proses melompat mundur sesudah worker menulis cap,
atau suntingan manual baris Setting) menghasilkan umur negatif
yang selalu di bawah 2 menit, jadi indikator "Sistem aktif"
tetap menyala sampai cap masa depan itu ditambah 2 menit lewat
— worker yang sudah mati diklaim hidup berjam-jam/bertahun-tahun
mengikuti jauhnya cap. Kelas yang sama dengan cap potret uplink
masa depan yang dinilai kedaluwarsa (putaran 199,
_snapshot_age_s): umur negatif bukan kesegaran. Worker yang
memang hidup menulis ulang heartbeat tiap 30 detik, jadi cap
masa depan yang sah menyembuh sendiri pada tulisan berikutnya;
cap mentahnya tetap dikembalikan apa adanya di
worker_heartbeat_at.
"""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.main import system_status
from app.models.user import User


async def _status(last):
    user = User(id=1, username="uji", full_name="Uji",
                password_hash="x", role="superadmin")
    db = MagicMock()
    result = MagicMock()
    result.one = MagicMock(return_value=(last, 1, 0, None))
    db.execute = AsyncMock(return_value=result)
    return await system_status(
        SimpleNamespace(headers={}), user=user, db=db)


@pytest.mark.asyncio
async def test_heartbeat_masa_depan_bukan_worker_hidup():
    now = datetime.now(UTC)
    for last in (now + timedelta(seconds=30),
                 now + timedelta(days=365)):
        out = await _status(last)
        assert out["worker_alive"] is False
        # Cap mentah tetap jujur, tidak dikosongkan/dijepit.
        assert out["worker_heartbeat_at"] == last


@pytest.mark.asyncio
async def test_heartbeat_segar_dan_basi_tetap_sama():
    now = datetime.now(UTC)
    assert (await _status(now - timedelta(seconds=30)))[
        "worker_alive"] is True
    assert (await _status(now - timedelta(minutes=3)))[
        "worker_alive"] is False
    assert (await _status(None))["worker_alive"] is False
