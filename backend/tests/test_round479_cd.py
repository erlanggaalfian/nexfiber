"""Putaran 479 (C job/worker + D integrasi device).

Finalisasi zombie transport (putaran 245) menjanjikan
disconnect_incomplete=False hanya bila disconnect tuntas dan
thread perintah terbukti berakhir. Tetapi kegagalan men-spawn
thread disconnect itu sendiri ditelan diam-diam di disconnect()
dan _poison(): bila spawn gagal (executor shutdown saat worker
berhenti, objek koneksi tanpa disconnect), tidak ada thread
pending yang dinilai, sehingga disconnect() memfinalisasi
False padahal sesi perangkat tidak pernah ditutup. Bukti
bersih palsu itu membuat worker tidak memasang cap zombie dan
lantai retry, dan penulis berikutnya membuka sesi config
kedua selagi sesi lama masih hidup di perangkat.
"""

import pytest

from app.drivers.transport.ssh import SshTransport
from app.drivers.transport.telnet import TelnetTransport


class _Conn:
    def disconnect(self):  # pragma: no cover - tidak pernah ter-spawn
        pass


class _Poisoned:
    disconnect_incomplete = True


def _transport(cls):
    transport = cls(host="10.0.0.1", username="a", password="x")
    transport._conn = _Conn()
    return transport


def _spawn_gagal(*_args, **_kwargs):
    raise RuntimeError("cannot schedule new futures after shutdown")


@pytest.mark.parametrize("cls", [SshTransport, TelnetTransport])
@pytest.mark.asyncio
async def test_spawn_disconnect_gagal_bukan_bukti_tuntas(cls):
    transport = _transport(cls)
    poisoned = _Poisoned()
    transport.register_poisoned(poisoned)
    transport._spawn_thread = _spawn_gagal

    await transport.disconnect()

    assert transport.disconnect_incomplete is True
    assert poisoned.disconnect_incomplete is True


@pytest.mark.parametrize("cls", [SshTransport, TelnetTransport])
@pytest.mark.asyncio
async def test_spawn_disconnect_poison_gagal_bukan_bukti_tuntas(cls):
    transport = _transport(cls)
    poisoned = _Poisoned()
    transport.register_poisoned(poisoned)
    transport._spawn_thread = _spawn_gagal

    # Sesi teracuni timeout perintah: disconnect latarnya gagal
    # ter-spawn, jadi sesi tidak pernah ditutup. disconnect()
    # sesudahnya tidak boleh memfinalisasi bersih hanya karena
    # tidak ada thread pending yang tersisa untuk dinilai.
    transport._poison()
    await transport.disconnect()

    assert transport.disconnect_incomplete is True
    assert poisoned.disconnect_incomplete is True
