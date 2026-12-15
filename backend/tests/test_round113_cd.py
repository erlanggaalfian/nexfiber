"""Putaran 113 (C job/worker + D integrasi device).

D113-1: `_walk_octets` memeriksa suffix OID only komponen
pertama, sehingga OID lebih dalam dari daun target
("{prefix}.7.99") terbaca sebagai counter posisi 7. Suffix wajib
persis satu komponen lewat _oid_suffix_ints, definisi ketat yang
sama dengan walk driver lain (temuan warisan putaran 112).

D113-2: walk SNMPv1 mengurai balasan nextCmd sebagai daftar
baris (var_binds[0][0]), padahal pysnmp mengembalikan daftar
datar ObjectType seperti getCmd. ObjectType[0] adalah
ObjectIdentity dan mengurainya mengiterasi komponen OID menjadi
ValueError, jadi setiap walk v1 ke agen nyata gagal "balasan
baris is unknown". Tes memakai ObjectType pysnmp sungguhan
ter-resolve, not fake berbentuk baris.

D113-3: pembacaan skalar MIB-2 (sysUpTime/sysName/sysLocation)
mengambil baris pertama walk apa pun suffix-nya. Skalar hanya
sah on instance .0; instance lebih dalam dari agen rusak
not bacaan skalar yang diminta. Temperature (kolom tabel berindeks)
tetap baris pertama.
"""

import pytest
from pysnmp.hlapi.asyncio import ObjectIdentity, ObjectType, SnmpEngine
from pysnmp.proto.rfc1902 import Counter64, OctetString
from pysnmp.smi.view import MibViewController

from app.core.exceptions import DriverError
from app.drivers.transport.snmp import SnmpTransport
from app.drivers.zte_c320 import ZteC320Driver
from app.services import onu_traffic_service as svc

BASE = "1.3.6.1.4.1.3902.1082.500.4.2.2.2.1.1"
IFINDEX = 285279745
LEAF = f"{BASE}.{IFINDEX}.7"


class _FakeSnmp:
    host = "192.0.2.113"
    port = 161

    def __init__(self, rows):
        self._rows = rows

    async def get(self, _oid):
        raise DriverError("genErr")

    async def bulkwalk(self, prefix, stop_oid=None):
        return list(self._rows)


# --- D113-1: suffix _walk_octets persis satu komponen -----------------------


@pytest.mark.asyncio
async def test_walk_octets_oid_lebih_dalam_tidak_diadopsi():
    """OID {prefix}.7.99 not daun posisi 7: counter-nya tidak
    boleh dijawab sebagai traffic ONU 7."""
    snmp = _FakeSnmp(rows=[(f"{LEAF}.99", Counter64(424242))])
    with pytest.raises(DriverError):
        await svc._walk_octets(snmp, BASE, IFINDEX, 7)


@pytest.mark.asyncio
async def test_walk_octets_daun_persis_menang_atas_baris_dalam():
    """Baris dalam dilewati, daun persis sesudahnya tetap terbaca."""
    snmp = _FakeSnmp(rows=[
        (f"{LEAF}.99", Counter64(424242)),
        (LEAF, Counter64(777)),
    ])
    assert await svc._walk_octets(snmp, BASE, IFINDEX, 7) == (777, 64)


@pytest.mark.asyncio
async def test_walk_octets_suffix_bukan_angka_dilewati():
    snmp = _FakeSnmp(rows=[
        (f"{BASE}.{IFINDEX}.tujuh", Counter64(1)),
        (LEAF, Counter64(555)),
    ])
    assert await svc._walk_octets(snmp, BASE, IFINDEX, 7) == (555, 64)


# --- D113-2: walk v1 bentuk datar ObjectType ---------------------------------


def _resolved_varbind(oid: str, value) -> ObjectType:
    """ObjectType ter-resolve seperti balasan nextCmd pysnmp nyata."""
    engine = SnmpEngine()
    mvc = MibViewController(engine.getMibBuilder())
    return ObjectType(ObjectIdentity(oid), value).resolveWithMib(mvc)


@pytest.mark.asyncio
async def test_walk_v1_bentuk_datar_objecttype(monkeypatch):
    """nextCmd pysnmp mengembalikan tuple[ObjectType] datar:
    walk v1 wajib membacanya, not gagal bentuk baris."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")
    calls = {"n": 0}

    async def fake_next_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, (_resolved_varbind(
                "1.3.6.1.2.1.1.1.0", OctetString("hello")),))
        if calls["n"] == 2:
            return (None, 0, 0, (_resolved_varbind(
                "1.3.6.1.2.1.1.3.0", Counter64(4242)),))
        return (None, 2, 1, ())

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next_cmd)
    rows = await t.bulkwalk("1.3.6.1.2.1.1")
    assert [oid for oid, _v in rows] == [
        "1.3.6.1.2.1.1.1.0", "1.3.6.1.2.1.1.3.0"]
    assert str(rows[0][1]) == "hello"
    assert int(rows[1][1]) == 4242


@pytest.mark.asyncio
async def test_walk_v1_bentuk_baris_lama_tetap_diterima(monkeypatch):
    """Kontrol: fake berbentuk baris [[(oid, nilai)]] (transport
    lain) tetap terbaca seperti sebelumnya."""
    t = SnmpTransport("10.0.0.1", "public", 161, version="1")
    calls = {"n": 0}

    async def fake_next_cmd(*_args, **_kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return (None, 0, 0, [[("1.3.6.1.2.1.1.1.0", "hello")]])
        return (None, 2, 1, [])

    monkeypatch.setattr("app.drivers.transport.snmp.nextCmd", fake_next_cmd)
    rows = await t.bulkwalk("1.3.6.1.2.1.1")
    assert rows == [("1.3.6.1.2.1.1.1.0", "hello")]


# --- D113-3: skalar MIB-2 hanya instance .0 ----------------------------------


class _FakeWalkSnmp:
    def __init__(self, rows_by_oid):
        self._rows_by_oid = rows_by_oid

    async def bulkwalk(self, oid, stop_oid=None):
        return list(self._rows_by_oid.get(oid, []))


def _driver(rows_by_oid) -> ZteC320Driver:
    driver = ZteC320Driver(
        host="10.0.0.1", cli_username="a", cli_password="x",
        cli_protocol="ssh", cli_port=22, snmp_community="public",
        snmp_port=161,
    )
    driver._snmp = _FakeWalkSnmp(rows_by_oid)
    return driver


@pytest.mark.asyncio
async def test_uptime_instance_lebih_dalam_bukan_skalar():
    driver = _driver({"1.3.6.1.2.1.1.3": [("1.3.6.1.2.1.1.3.0.5", 99900)]})
    assert await driver._snmp_uptime_seconds() is None


@pytest.mark.asyncio
async def test_uptime_instance_nol_terbaca():
    driver = _driver({"1.3.6.1.2.1.1.3": [
        ("1.3.6.1.2.1.1.3.0", 1234500),
        ("1.3.6.1.2.1.1.3.0.5", 99900),
    ]})
    assert await driver._snmp_uptime_seconds() == 12345


@pytest.mark.asyncio
async def test_sysname_instance_bukan_nol_tidak_terbaca():
    driver = _driver({"1.3.6.1.2.1.1.5": [("1.3.6.1.2.1.1.5.7", "OLT-X")]})
    assert await driver._snmp_first_str("1.3.6.1.2.1.1.5") is None


@pytest.mark.asyncio
async def test_sysname_instance_nol_terbaca():
    driver = _driver({"1.3.6.1.2.1.1.5": [("1.3.6.1.2.1.1.5.0", "OLT-X")]})
    assert await driver._snmp_first_str("1.3.6.1.2.1.1.5") == "OLT-X"


@pytest.mark.asyncio
async def test_suhu_tabel_berindeks_tetap_baris_pertama():
    """Kontrol: temperature adalah kolom tabel berindeks papan/sensor,
    not skalar .0; baris pertama tetap dipakai."""
    driver = _driver({
        "1.3.6.1.4.1.3902.1015.2.1.3.2": [
            ("1.3.6.1.4.1.3902.1015.2.1.3.2.1", 41.5)]})
    assert await driver._snmp_temperature_c() == 41.5
