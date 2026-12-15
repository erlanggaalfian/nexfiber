"""Putaran 661 backend: IP manajemen INET ber-netmask.

Kolom onus.ip_address bertipe INET, jadi nilai ber-netmask
seperti 10.0.0.5/24 adalah bentuk sah kolom itu (putaran 622
mengakui bacaan IPv4Interface-nya, putaran 643 mengakui host-nya
sebagai IP terpakai pool). Tetapi kesamaan INET Postgres menilai
netmask juga: '10.0.0.5/24'::inet tidak sama dengan
'10.0.0.5'::inet. Tiga perbandingan host IP manajemen masih
memakai kesamaan INET polos, sehingga pemegang ber-netmask tidak
terlihat:

- static_mgmt_ip_holder melewatkannya, jadi IP manajemen statis
  yang sama bisa dipasang ke ONU kedua pada VLAN yang sama;
- hitungan ambiguitas _device_foreign tidak menghitungnya, jadi
  device yang IP-nya diperebutkan dua ONU dinilai tak ambigu dan
  panel/aksi TR-069 bisa menyasar CPE pelanggan lain;
- cabang IP _match_devices tidak memuat barisnya, jadi device
  tak teratribusi atau teratribusi ke pemegang polos saja.

canonical_ip Python juga menolak bentuk interface itu, jadi
klaim IP baris yang termuat lewat serial dan bukti ip_matches
ikut hilang. Perbandingan wajib menilai host-nya saja
(host(ip_address) di SQL, ip_interface().ip di Python), dengan
indeks ekspresi host(ip_address) supaya cabang IP tetap probe
indeks, bukan pemindaian penuh.
"""

import pytest
from sqlalchemy.dialects import postgresql

from app.repositories import onu_repo
from app.services import genieacs_service as acs
from app.services import tr069_service


class _CaptureDb:
    def __init__(self, scalar_result=None):
        self.stmts = []
        self.scalar_result = scalar_result

    async def scalar(self, stmt):
        self.stmts.append(stmt)
        return self.scalar_result

    async def execute(self, stmt):
        self.stmts.append(stmt)

        class _Result:
            def scalars(self):
                return self

            def all(self):
                return []

            def __iter__(self):
                return iter(())

        return _Result()


def _sql(stmt) -> str:
    return str(stmt.compile(dialect=postgresql.dialect())).lower()


def test_canonical_ip_menilai_host_bentuk_interface():
    assert acs.canonical_ip("10.0.0.5/24") == "10.0.0.5"
    assert acs.canonical_ip(" 10.0.0.5/32 ") == "10.0.0.5"
    assert acs.canonical_ip("2001:db8::1/64") == "2001:db8::1"
    # Bentuk polos dan sampah tidak berubah semantiknya.
    assert acs.canonical_ip("10.0.0.5") == "10.0.0.5"
    assert acs.canonical_ip("10.0.0.5/999") is None
    assert acs.canonical_ip("bukan-ip") is None


@pytest.mark.asyncio
async def test_pemegang_ip_manajemen_menilai_host_inet():
    db = _CaptureDb()
    assert await onu_repo.static_mgmt_ip_holder(
        db, 1, "10.0.0.5", 100, 9) is None
    assert "host(onus.ip_address)" in _sql(db.stmts[0])


@pytest.mark.asyncio
async def test_ambiguitas_device_asing_menilai_host_inet():
    class _Client:
        def serial_matches(self, serial, raw):
            return False

        def ip_matches(self, mgmt_ip, raw):
            return True

    class _Onu:
        id = 7
        serial_number = "FHTT0123ABCD"
        genieacs_device_id = None
        pppoe_username = None

    db = _CaptureDb(scalar_result=1)
    # Panggilan pertama _active_genieacs_holder (None), kedua
    # hitungan pemegang IP manajemen (1 = tak ambigu).
    results = iter([None, 1])

    async def scalar(stmt):
        db.stmts.append(stmt)
        return next(results)

    db.scalar = scalar
    assert await tr069_service._device_foreign(
        db, _Onu(), "device-1", {}, _Client(), "10.0.0.5") is None
    assert "host(onus.ip_address)" in _sql(db.stmts[-1])


@pytest.mark.asyncio
async def test_cabang_ip_match_devices_menilai_host_inet():
    class _User:
        role = "superadmin"
        id = 1
        admin_id = None

    devices = [{
        "_id": "device-1",
        "InternetGatewayDevice": {
            "DeviceInfo": {"SerialNumber": {"_value": "FHTT0123ABCD"}},
            "ManagementServer": {
                "ConnectionRequestURL": {
                    "_value": "http://10.0.0.5:7547/"}},
        },
    }]
    db = _CaptureDb()
    await tr069_service._match_devices(db, _User(), devices)
    assert db.stmts, "kandidat serial/IP harus ditanyakan ke DB"
    assert "host(onus.ip_address)" in _sql(db.stmts[0])


def test_indeks_ekspresi_host_ip_manajemen_ada():
    from app.models.onu import Onu

    indexes = {index.name: index for index in Onu.__table__.indexes}
    index = indexes.get("ix_onus_ip_host_active")
    assert index is not None
    expressions = [str(expr) for expr in index.expressions]
    assert any("host(ip_address)" in expr for expr in expressions)
