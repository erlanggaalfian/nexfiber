"""Putaran 337 E/F: plafon cache berkunci host/username.

E337-1: _UPLINK_NAMES_CACHE dan _UPLINK_STANZA_CACHE driver ZTE
berkunci host:port OLT tanpa plafon dan tanpa sapuan kedaluwarsa:
OLT terhapus/berganti host/port meninggalkan entri (stanza berisi
dict per port) selamanya selama proses worker/API hidup, pola yang
sudah diplafon di cache interfaces (256, putaran 190) dan cache
Graph Data (256, putaran 192). Eviksi hanya berarti penemuan/
bacaan stanza berikutnya membaca live lagi.

E337-2: _file_write_state VPN berkunci username tunnel tanpa
plafon: tunnel terhapus lewat jalur selain _ccd_delete (atau
username berganti-ganti) meninggalkan digest selamanya. Eviksi
hanya berarti berkas ditulis ulang siklus berikutnya, perilaku
yang memang sudah terjadi sesudah jendela rekonsiliasi.
"""

import time

import pytest

from app.drivers import zte_c320
from app.drivers.types import InterfaceStatus
from app.drivers.zte_c320 import ZteC320Driver
from app.services import vpn_service as vpn

_PORT = "xgei_1/3/2"
_STANZA = """interface xgei_1/3/2
  no shutdown
  description Up_Link
  switchport mode trunk
  switchport vlan 1,15,100 tag
!
end"""


def _driver(host="192.0.2.337"):
    drv = object.__new__(ZteC320Driver)
    drv._host = host
    drv._cli_port = 22
    return drv


@pytest.mark.asyncio
async def test_cache_nama_uplink_berplafon_dan_menyapu_kedaluwarsa():
    now = time.monotonic()
    # 300 host lama: separuh kedaluwarsa, separuh segar.
    for i in range(300):
        age = zte_c320._UPLINK_NAMES_TTL_S + 60 if i < 150 else 0
        zte_c320._UPLINK_NAMES_CACHE[f"10.9.0.{i}:22"] = (
            now - age, [_PORT], [])
    drv = _driver()

    async def discover():
        return [_PORT], [], {}

    async def read(names, groups, discovered, force=False):
        return [InterfaceStatus(name=_PORT, link="up")]

    drv._discover_uplinks = discover
    drv._read_uplinks = read
    rows = await drv.fetch_interfaces()
    assert [r.name for r in rows] == [_PORT]
    cache = zte_c320._UPLINK_NAMES_CACHE
    assert len(cache) <= 256
    # Entri host ini yang baru disimpan tidak ikut terbuang, dan
    # entri kedaluwarsa disapu lebih dulu daripada yang segar.
    assert "192.0.2.337:22" in cache
    assert not any(f"10.9.0.{i}:22" in cache for i in range(150))
    assert "10.9.0.299:22" in cache


def test_cache_nama_kedaluwarsa_dibuang_saat_dibaca():
    zte_c320._UPLINK_NAMES_CACHE["192.0.2.338:22"] = (
        time.monotonic() - zte_c320._UPLINK_NAMES_TTL_S - 1,
        [_PORT], [])
    assert zte_c320._cached_uplinks("192.0.2.338", 22) is None
    assert "192.0.2.338:22" not in zte_c320._UPLINK_NAMES_CACHE


@pytest.mark.asyncio
async def test_cache_stanza_uplink_berplafon():
    now = time.monotonic()
    for i in range(300):
        # Semua masih segar (umur < TTL 60 detik): yang diuji
        # plafon kerasnya, bukan sapuan kedaluwarsa.
        zte_c320._UPLINK_STANZA_CACHE[f"10.9.1.{i}:22"] = (
            now - i * 0.1, {_PORT: {"description": "lama"}})
    drv = _driver()

    class _FakeSnmp:
        async def bulkwalk(self, base_oid, stop_oid=None):
            return []

    drv._snmp = _FakeSnmp()

    async def read(cli, command, read_timeout=60):
        return _STANZA

    async def run_cli_tasks(tasks):
        for task in tasks:
            await task(object())

    drv._read = read
    drv._run_cli_tasks = run_cli_tasks
    rows = await drv._read_uplinks(
        [_PORT], [], {_PORT: InterfaceStatus(name=_PORT, link="up")})
    assert rows[0].description == "Up_Link"
    cache = zte_c320._UPLINK_STANZA_CACHE
    assert len(cache) <= 256
    assert "192.0.2.337:22" in cache
    # Yang tertua (umur terbesar) terbuang, yang terbaru bertahan.
    assert "10.9.1.299:22" not in cache
    assert "10.9.1.0:22" in cache


@pytest.mark.asyncio
async def test_state_penulisan_vpn_berplafon(monkeypatch):
    now = time.monotonic()
    for i in range(5100):
        vpn._file_write_state[f"ccd:tunnel-{i}"] = ("digest", now - i)

    async def fake_run(args, *, stdin=None, timeout=30.0):
        return None

    monkeypatch.setattr(vpn, "_run", fake_run)
    await vpn._write_helper_file(
        "ccd:tunnel-baru", ["sudo", vpn.HELPER, "ccd-write", "tunnel-baru"],
        "iroute 10.0.0.0 255.255.255.0\n", reconcile=True)
    assert len(vpn._file_write_state) <= 5000
    assert "ccd:tunnel-baru" in vpn._file_write_state
    assert "ccd:tunnel-5099" not in vpn._file_write_state
    assert "ccd:tunnel-0" in vpn._file_write_state
