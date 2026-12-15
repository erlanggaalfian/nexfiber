"""Putaran 491 backend (rotasi C job/worker + D integrasi device).

D491-1: decode_optical_ifindex hanya menuntut penanda skema
(1<<28) sebagai batas bawah lalu memask slot/port ke satu byte,
sehingga bit di atas penanda (29-31, bahkan di atas 32 bit dari
suffix OID 10 digit) hilang diam-diam dan index korup tunggal
terlipat ke PON sah yang sama dengan index aslinya. Decoder
saudaranya decode_pon_ifindex menolak bentuk yang sama lewat
slot mustahil. Baris optik/trafik korup tunggal itu menempel ke
ONU PON tersebut tanpa pesaing yang mengkonflikkannya, pola
baris korup tunggal putaran 203 D2.
"""

import pytest

from app.drivers.zte_c320 import (
    OID_ONU_RX_POWER,
    ZteC320Driver,
    decode_optical_ifindex,
)

# Index optik sah PON 6/1 terverifikasi perangkat (putaran 203).
_LEGIT = 285279745


def _driver() -> ZteC320Driver:
    return ZteC320Driver(
        host="192.0.2.49", cli_username="x", cli_password="y",
        cli_protocol="ssh", cli_port=22, snmp_community="z",
        snmp_port=161)


def test_decode_optical_ifindex_bit_di_atas_penanda_ditolak():
    assert decode_optical_ifindex(_LEGIT) == (6, 1)
    # Bit 29-31 bukan field skema (penanda 28, rack 24-27,
    # shelf 16-23, slot 8-15, port 0-7): index berbit itu
    # bukan index 1082.500, bukan PON 6/1.
    assert decode_optical_ifindex(_LEGIT | (1 << 29)) == (0, 0)
    assert decode_optical_ifindex(_LEGIT | (7 << 29)) == (0, 0)
    # Suffix OID 10 digit (_safe_int) bisa melewati 32 bit;
    # kelebihannya tidak boleh terlipat ke PON yang sama.
    assert decode_optical_ifindex(_LEGIT + (1 << 32)) == (0, 0)
    # Rack/shelf selain 1 tetap ditoleransi seperti sebelumnya
    # (desain putaran 203: konflik dinilai penjaga duplikat).
    assert decode_optical_ifindex(
        (1 << 28) | (2 << 24) | (3 << 16) | (6 << 8) | 1) == (6, 1)


@pytest.mark.asyncio
async def test_fetch_optical_index_bit_tinggi_dilewati(monkeypatch):
    driver = _driver()

    async def fake_bulkwalk(base_oid):
        if base_oid == OID_ONU_RX_POWER:
            return [
                (f"{OID_ONU_RX_POWER}.{_LEGIT}.1.1", 5470),
                # Baris korup tunggal berbit di atas penanda:
                # sebelumnya menempel ke PON 6/1 ONU 2.
                (f"{OID_ONU_RX_POWER}.{_LEGIT | (1 << 29)}.2.1", 5470),
            ]
        return []

    monkeypatch.setattr(driver._snmp, "bulkwalk", fake_bulkwalk)
    samples = await driver.fetch_optical(None, None)
    assert [(s.slot, s.port, s.onu_id) for s in samples] == [(6, 1, 1)]
