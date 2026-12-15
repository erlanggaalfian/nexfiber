"""Putaran 536 C/D: cap epoch settings ber-int raksasa.

Cap zombie tulis sinkron (cli_write_zombie_epoch_active) dan cap
berakhir sesi baca (cli_read_ended_since) di app/core/db.py
menjanjikan cap korup menjawab False (bukan bukti). Nilai epoch
dari JSONB settings bisa berupa int berdigit ratusan (suntingan
manual/baris korup, kelas yang sama dengan penjaga panjang SQL
putaran 262 dan safe_float putaran 148): float() atas int semacam
itu melempar OverflowError, bukan inf. Pada cli_read_ended_since
galat itu merambat ke probe _other_cli_activity worker yang
menilai probe gagal sebagai tidak diketahui dan menunda
penolakan sesi tanpa penalti, padahal cap korup bukan bukti sesi
lain aktif. Pada cap zombie, jalur SQL klaim menjawab tidak
aktif untuk cap yang sama (batas panjang 262) sedangkan jalur
Python meledak.
"""

import time
from datetime import UTC, datetime, timedelta

import pytest

from app.core.db import cli_read_ended_since, cli_write_zombie_epoch_active

HUGE = 10**400


class _ScalarDb:
    def __init__(self, value):
        self._value = value

    async def scalar(self, _stmt, params=None):
        return self._value


def test_cap_zombie_int_raksasa_bukan_bukti():
    now = 1_800_000_000.0
    assert cli_write_zombie_epoch_active(HUGE, now) is False
    assert cli_write_zombie_epoch_active(-HUGE, now) is False
    # Cap sah tetap dinilai seperti sebelumnya.
    assert cli_write_zombie_epoch_active(now - 10, now) is True
    assert cli_write_zombie_epoch_active(now - 301, now) is False
    # Epoch berbentuk string tetap cap korup (paritas SQL 262).
    assert cli_write_zombie_epoch_active(str(int(now)), now) is False


@pytest.mark.asyncio
async def test_cap_sesi_baca_int_raksasa_bukan_bukti():
    since = datetime.now(UTC) - timedelta(minutes=5)
    for ended in (HUGE, -HUGE):
        assert await cli_read_ended_since(
            _ScalarDb({"ended_epoch": ended}), "dkey-536", since) is False
    # Cap sah dalam jendela tetap bukti.
    assert await cli_read_ended_since(
        _ScalarDb({"ended_epoch": time.time() - 60}),
        "dkey-536", since) is True
    # Epoch berbentuk string tetap cap korup.
    assert await cli_read_ended_since(
        _ScalarDb({"ended_epoch": str(int(time.time()))}),
        "dkey-536", since) is False
