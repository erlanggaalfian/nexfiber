"""Putaran 407 backend (rotasi D integrasi device).

D407-1: fetch_health menyatakan cli_read True walau
        `show processor` menjawab tanpa penanda error tetapi
        tidak ter-parse menghasilkan beban sama sekali (header
        saja, baris --%, slot berkonflik, persen di luar
        0..100). Gerbang cli_read hanya menilai kartu dan
        versi, jadi cap health_cli_at maju padahal CPU/RAM
        yang tampil basi dan sinkron mengosongkan beban per
        kartu. Keluaran processor yang tidak menghasilkan
        nilai sama tidak terbacanya dengan perintah yang
        gagal; kartu dan versi tetap dikembalikan dan cap
        SNMP tidak terpengaruh.
"""
from contextlib import asynccontextmanager

import pytest

from app.drivers.zte_c320 import ZteC320Driver

_CARD = (
    "Rack Shelf Slot CfgType RealType Port HardVer SoftVer Status\n"
    "1 1 0 SCXN SCXN 2 V1.0 V5.10.50 online\n"
    "1 1 2 GTGH GTGH 16 V1.0 V2.0 INSERVICE\n")


def _health_driver(processor_out: str) -> ZteC320Driver:
    driver = ZteC320Driver.__new__(ZteC320Driver)

    @asynccontextmanager
    async def fake_open_cli():
        yield object()

    async def fake_read(_cli, command, read_timeout=60):
        if command == "show card":
            return _CARD
        if command == "show processor":
            return processor_out
        return "1/1/0 firmware MVR V5.10.50.30 2024\n"

    async def fake_temp():
        return 43.0

    async def fake_uptime():
        return 12345

    async def fake_uplinks():
        return ["gei_1/3/1"]

    async def fake_str(_oid):
        return None

    driver._open_cli = fake_open_cli
    driver._read = fake_read
    driver._snmp_temperature_c = fake_temp
    driver._snmp_uptime_seconds = fake_uptime
    driver._list_uplink_ports = fake_uplinks
    driver._snmp_first_str = fake_str
    return driver


@pytest.mark.parametrize("processor_out", [
    # Header saja, tanpa baris beban.
    "Rack Shelf Slot Cpu1 Cpu2 Cpu3 MemSize Mem\n",
    # Baris beban tanpa bacaan.
    "1 1 0 --% --% --% 1024 --%\n",
    # Dua baris slot sama berkonflik: dikeluarkan parser.
    "1 1 0 5% 6% 7% 1024 40%\n1 1 0 9% 6% 7% 1024 40%\n",
    # Persen mustahil di luar 0..100 menjadi tidak terbaca.
    "1 1 0 150% 6% 7% 1024 140%\n",
])
async def test_health_processor_tidak_terparse_cli_read_tidak_maju(processor_out):
    health = await _health_driver(processor_out).fetch_health()
    assert health.cli_read is False
    assert health.cpu_pct is None
    assert health.ram_pct is None
    # Kartu dan versi tetap kembali, cap SNMP tetap maju.
    assert [c.slot for c in health.cards] == [0, 2]
    assert health.software_version is not None
    assert health.snmp_read is True


async def test_health_processor_bersih_cli_read_maju():
    health = await _health_driver(
        "1 1 0 5% 6% 7% 1024 40%\n").fetch_health()
    assert health.cli_read is True
    assert health.cpu_pct == 5.0
    assert health.ram_pct == 40.0
